// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::sync::{Arc, Weak};

use blitnoi_proto::{
    Block, Element, ForwardMsg, NewSession, WidgetState, WidgetStates, delta, element, forward_msg,
};
use bytes::Bytes;
use prost::Message;

use crate::{Blob, ContentStore, Effects, Error, to_u64, to_usize, wire};
use wire::operation::Change;

// Node's run/fragment/script fields all have one-byte protobuf tags.
const fn string_field_cost(value: &str) -> usize {
    if value.is_empty() {
        0
    } else {
        prost::encoding::encoded_len_varint(to_u64(value.len()))
            .saturating_add(value.len())
            .saturating_add(1)
    }
}

// The encoded lengths of protobuf fields under one-byte tags (field numbers
// below 16), as prost writes them: a stored node is measured from its fields,
// without building the wire node it would encode to.
const fn delimited_len(len: usize) -> usize {
    prost::encoding::encoded_len_varint(to_u64(len))
        .saturating_add(len)
        .saturating_add(1)
}

const fn uint_field_len(value: u64) -> usize {
    if value == 0 {
        0
    } else {
        prost::encoding::encoded_len_varint(value).saturating_add(1)
    }
}

fn packed_len(values: &[u32]) -> usize {
    if values.is_empty() {
        0
    } else {
        delimited_len(
            values
                .iter()
                .map(|value| prost::encoding::encoded_len_varint(u64::from(*value)))
                .sum(),
        )
    }
}

fn packed_len64(values: &[u64]) -> usize {
    if values.is_empty() {
        0
    } else {
        delimited_len(
            values
                .iter()
                .map(|value| prost::encoding::encoded_len_varint(*value))
                .sum(),
        )
    }
}

/// `total` with a cost it counted swapped for `new`. The costs are sizes of
/// what a session holds in memory, so their sum stays far below `usize::MAX`;
/// giving back a cost the total did not count is a bug, which a debug build
/// reports.
fn recount(total: usize, old: usize, new: usize) -> usize {
    debug_assert!(old <= total, "a cost the total did not count");
    total.saturating_sub(old).saturating_add(new)
}

/// What a metadata message, or the run, weighs in the session's state: its
/// encoding and 128 bytes for the map's entry.
fn metadata_cost(message: &impl Message) -> usize {
    message.encoded_len().saturating_add(128)
}

/// The identities a run's nodes share (the run's ID, the script's hash, a
/// fragment's ID), one allocation for all the nodes that carry them.
#[derive(Debug, PartialEq, Eq)]
struct RunIdentity {
    run_id: Box<str>,
    fragment_id: Box<str>,
    active_script_hash: Box<str>,
}

impl RunIdentity {
    /// The encoded length of the three fields, under one-byte tags.
    #[expect(
        clippy::arithmetic_side_effects,
        reason = "an encoded length of what the session holds in memory, far below usize::MAX"
    )]
    fn wire_len(&self) -> usize {
        string_field_cost(&self.run_id)
            + string_field_cost(&self.fragment_id)
            + string_field_cost(&self.active_script_hash)
    }
}

/// A position's path: the page's section and an index per level. Up to four
/// levels, which most pages stay within, it is held inline, so that the map's
/// key costs no allocation of its own; deeper paths are boxed. It orders and
/// compares as the slice it holds, so a slice looks it up.
#[derive(Clone)]
enum Path {
    Inline(u8, [u32; 4]),
    Heap(Box<[u32]>),
}

impl Path {
    fn push(&mut self, index: u32) {
        match self {
            Self::Inline(len, indices) if usize::from(*len) < indices.len() => {
                if let Some(slot) = indices.get_mut(usize::from(*len)) {
                    *slot = index;
                }
                *len = len.saturating_add(1);
            }
            Self::Inline(..) | Self::Heap(_) => {
                let mut indices = self.to_vec();
                indices.push(index);
                *self = Self::Heap(indices.into_boxed_slice());
            }
        }
    }
}

impl From<&[u32]> for Path {
    fn from(indices: &[u32]) -> Self {
        if let Ok(len) = u8::try_from(indices.len())
            && indices.len() <= 4
        {
            let mut inline = [0; 4];
            if let Some(slots) = inline.get_mut(..indices.len()) {
                slots.copy_from_slice(indices);
            }
            Self::Inline(len, inline)
        } else {
            Self::Heap(indices.into())
        }
    }
}

impl From<Vec<u32>> for Path {
    fn from(indices: Vec<u32>) -> Self {
        Self::from(indices.as_slice())
    }
}

impl std::ops::Deref for Path {
    type Target = [u32];
    fn deref(&self) -> &[u32] {
        match self {
            Self::Inline(len, indices) => indices.get(..usize::from(*len)).unwrap_or(&[]),
            Self::Heap(indices) => indices,
        }
    }
}

impl std::borrow::Borrow<[u32]> for Path {
    fn borrow(&self) -> &[u32] {
        self
    }
}

impl PartialEq for Path {
    fn eq(&self, other: &Self) -> bool {
        **self == **other
    }
}

impl Eq for Path {}

impl PartialOrd for Path {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Path {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        (**self).cmp(&**other)
    }
}

impl std::fmt::Debug for Path {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        (**self).fmt(f)
    }
}

/// The transient elements shown at a position, with the run that wrote them.
#[derive(Clone)]
struct Transients {
    elements: Bytes,
    identity: Arc<RunIdentity>,
}

/// What the browser holds for a position: the node as the protocol sends it,
/// kept compact. The run identities are shared between the nodes of a run,
/// the content's hash and bytes are its blob's, payload references are
/// derived from their blobs and the path is the map's key; the wire node is
/// built when it is sent (`wire`), not stored beside its bodies. The journal
/// holds a copy of this for every node it inserted or replaced.
#[derive(Clone)]
struct NodeState {
    key: u64,
    generation: u64,
    identity: Arc<RunIdentity>,
    content: Option<Arc<Blob>>,
    /// `wire::content::Kind` of the content, when there is one.
    kind: i32,
    /// The content travels apart, by reference, rather than inline.
    external: bool,
    /// The large fields taken out of the content (S-26), by field path:
    /// fetched apart, kept apart.
    payloads: Box<[(Vec<u32>, Arc<Blob>)]>,
    transients: Option<Box<Transients>>,
}

/// What the tree keeps of a block, which the content holds whole: its kind
/// decides whether a replacement keeps the children, and a dialog's ID
/// whether it is the same dialog.
#[derive(Clone, PartialEq, Eq)]
struct BlockShape {
    kind: Option<std::mem::Discriminant<blitnoi_proto::block::Type>>,
    dialog: Option<Box<str>>,
}

impl BlockShape {
    fn of(block: &Block) -> Self {
        let dialog = matches!(block.r#type, Some(blitnoi_proto::block::Type::Dialog(_)));
        Self {
            kind: block.r#type.as_ref().map(std::mem::discriminant),
            dialog: block.id.as_deref().filter(|_| dialog).map(Box::from),
        }
    }
}

/// A position's content with what the tree alone needs to know about it: the
/// shape of a block, which decides whether a replacement keeps its children,
/// and the identities behind widget and lazy-source lookups.
#[derive(Clone)]
struct StoredNode {
    state: NodeState,
    block: Option<BlockShape>,
    toast: bool,
    widget_id: Option<Box<str>>,
    lazy_source_id: Option<Box<str>>,
    form_id: Option<Box<str>>,
}

impl std::ops::Deref for StoredNode {
    type Target = NodeState;
    fn deref(&self) -> &NodeState {
        &self.state
    }
}

impl std::ops::DerefMut for StoredNode {
    fn deref_mut(&mut self) -> &mut NodeState {
        &mut self.state
    }
}

const URL_PREFIX: &str = "_blitnoi/blob/";
const CONTENT_TYPE: &str = "application/x-protobuf";

fn reference(path: &[u32], blob: &Blob, epoch: &str) -> wire::PayloadReference {
    wire::PayloadReference {
        field_path: path.to_vec(),
        hash: blob.hash.clone(),
        size: to_u64(blob.bytes.len()),
        url: format!("{URL_PREFIX}{epoch}/{}", blob.hash),
        content_type: CONTENT_TYPE.into(),
    }
}

/// The encoded length of [`reference`], without building it.
#[expect(
    clippy::arithmetic_side_effects,
    reason = "an encoded length of what the session holds in memory, far below usize::MAX"
)]
fn reference_len(path: &[u32], blob: &Blob, epoch: &str) -> usize {
    packed_len(path)
        + string_field_cost(&blob.hash)
        + uint_field_len(to_u64(blob.bytes.len()))
        + delimited_len(URL_PREFIX.len() + epoch.len() + 1 + blob.hash.len())
        + delimited_len(CONTENT_TYPE.len())
}

/// What a frame adds to an effect's operation: the effect's own fields, its
/// originating command and source epoch at their longest, and the frame's.
const EFFECT_ENVELOPE: usize = 512;

/// The content an element or block effect carries, inline.
fn effect_body(operation: &wire::Operation) -> Option<&Bytes> {
    match operation.change.as_ref() {
        Some(Change::Replace(event)) => event.content.as_ref().map(|content| &content.data),
        _ => None,
    }
}

/// An effect's operation as it is sent once its content, `blob`, travels
/// apart: the content by reference, as an external node's.
fn send_apart(operation: &mut wire::Operation, blob: &Blob, epoch: &str) {
    if let Some(Change::Replace(event)) = operation.change.as_mut()
        && let Some(content) = event.content.as_mut()
    {
        content.data = Bytes::new();
        content.payloads = vec![reference(&[], blob, epoch)];
    }
}

impl NodeState {
    /// The node as the protocol sends it, at `path`, in `epoch`.
    fn wire(&self, path: &[u32], epoch: &str) -> wire::Node {
        let content = self.content.as_ref().map(|blob| wire::Content {
            kind: self.kind,
            data: if self.external {
                Bytes::new()
            } else {
                blob.bytes.clone()
            },
            hash: blob.hash.clone(),
            payloads: if self.external {
                vec![reference(&[], blob, epoch)]
            } else {
                self.payloads
                    .iter()
                    .map(|(field_path, field)| reference(field_path, field, epoch))
                    .collect()
            },
        });
        let (transients, transient_run_id, transient_fragment_id, transient_active_script_hash) =
            self.transients.as_ref().map_or_else(
                || (Bytes::new(), String::new(), String::new(), String::new()),
                |t| {
                    (
                        t.elements.clone(),
                        t.identity.run_id.to_string(),
                        t.identity.fragment_id.to_string(),
                        t.identity.active_script_hash.to_string(),
                    )
                },
            );
        wire::Node {
            key: self.key,
            path: path.to_vec(),
            generation: self.generation,
            run_id: self.identity.run_id.to_string(),
            fragment_id: self.identity.fragment_id.to_string(),
            active_script_hash: self.identity.active_script_hash.to_string(),
            content,
            transients,
            transient_run_id,
            transient_fragment_id,
            transient_active_script_hash,
        }
    }

    /// The encoded length of [`Self::wire`], from the stored fields alone: a
    /// delta measures its node several times, which would otherwise build
    /// and encode the wire node each time.
    #[expect(
        clippy::arithmetic_side_effects,
        reason = "an encoded length of what the session holds in memory, far below usize::MAX"
    )]
    fn wire_len(&self, path: &[u32], epoch: &str) -> usize {
        let content = self.content.as_ref().map_or(0, |blob| {
            // An enum is an int32: a negative value takes ten bytes.
            let kind = u64::try_from(self.kind).map_or(11, uint_field_len);
            let (data, payloads) = if self.external {
                (0, delimited_len(reference_len(&[], blob, epoch)))
            } else {
                (
                    if blob.bytes.is_empty() {
                        0
                    } else {
                        delimited_len(blob.bytes.len())
                    },
                    self.payloads
                        .iter()
                        .map(|(field_path, field)| {
                            delimited_len(reference_len(field_path, field, epoch))
                        })
                        .sum(),
                )
            };
            delimited_len(kind + data + string_field_cost(&blob.hash) + payloads)
        });
        let transients = self.transients.as_ref().map_or(0, |t| {
            (if t.elements.is_empty() {
                0
            } else {
                delimited_len(t.elements.len())
            }) + t.identity.wire_len()
        });
        uint_field_len(self.key)
            + packed_len(path)
            + uint_field_len(self.generation)
            + content
            + self.identity.wire_len()
            + transients
    }

    /// Whether `other` would send as the same wire node.
    fn same_wire(&self, other: &Self) -> bool {
        let same_blob = |a: &Option<Arc<Blob>>, b: &Option<Arc<Blob>>| match (a, b) {
            (Some(a), Some(b)) => Arc::ptr_eq(a, b),
            (None, None) => true,
            _ => false,
        };
        self.key == other.key
            && self.generation == other.generation
            && self.identity == other.identity
            && same_blob(&self.content, &other.content)
            && self.kind == other.kind
            && self.external == other.external
            && self.payloads.len() == other.payloads.len()
            && self
                .payloads
                .iter()
                .zip(&other.payloads)
                .all(|((p, a), (q, b))| p == q && Arc::ptr_eq(a, b))
            && match (&self.transients, &other.transients) {
                (Some(a), Some(b)) => a.elements == b.elements && a.identity == b.identity,
                (None, None) => true,
                _ => false,
            }
    }

    /// The bytes of the bodies this node references, which `cost` counts and
    /// the content store holds once for every session that references them:
    /// its field payloads, or its whole content when that is external.
    fn payload_cost(&self) -> usize {
        self.content
            .as_ref()
            .filter(|_| self.external)
            .map_or(0, |b| b.bytes.len())
            .saturating_add(self.payloads.iter().map(|(_, b)| b.bytes.len()).sum())
    }

    fn clear_content(&mut self) {
        self.content = None;
        self.external = false;
        self.payloads = Box::default();
    }
}

impl StoredNode {
    fn new(key: u64, identity: Arc<RunIdentity>) -> Self {
        Self {
            state: NodeState {
                key,
                generation: 0,
                identity,
                content: None,
                kind: 0,
                external: false,
                payloads: Box::default(),
                transients: None,
            },
            block: None,
            toast: false,
            widget_id: None,
            lazy_source_id: None,
            form_id: None,
        }
    }

    #[expect(
        clippy::arithmetic_side_effects,
        reason = "an encoded length of what the session holds in memory, far below usize::MAX"
    )]
    fn cost(&self, path: &[u32], epoch: &str) -> usize {
        self.wire_len(path, epoch)
            + self.widget_id.as_ref().map_or(0, |id| id.len())
            + self.lazy_source_id.as_ref().map_or(0, |id| id.len())
            + 312
            + self.payload_cost()
    }
}

/// The few identities a run's nodes share, handed out as one allocation
/// each: the last eight, the latest first, as a run's elements ask for the
/// same one in turn.
#[derive(Default)]
struct Interner(Vec<Arc<RunIdentity>>);

impl Interner {
    fn intern(
        &mut self,
        run_id: &str,
        fragment_id: &str,
        active_script_hash: &str,
    ) -> Arc<RunIdentity> {
        let same = |identity: &Arc<RunIdentity>| {
            &*identity.run_id == run_id
                && &*identity.fragment_id == fragment_id
                && &*identity.active_script_hash == active_script_hash
        };
        if let Some(first) = self.0.first()
            && same(first)
        {
            return Arc::clone(first);
        }
        if let Some(index) = self.0.iter().position(same) {
            let found = self.0.remove(index);
            self.0.insert(0, Arc::clone(&found));
            return found;
        }
        let made = Arc::new(RunIdentity {
            run_id: run_id.into(),
            fragment_id: fragment_id.into(),
            active_script_hash: active_script_hash.into(),
        });
        self.0.insert(0, Arc::clone(&made));
        self.0.truncate(8);
        made
    }

    /// `identity` with another run: a block's children renew it.
    fn with_run(&mut self, identity: &RunIdentity, run_id: &str) -> Arc<RunIdentity> {
        self.intern(run_id, &identity.fragment_id, &identity.active_script_hash)
    }
}

/// The fields of an element that carry large Arrow buffers, as protobuf field
/// numbers from the `Element` root; a repeated field is followed by the index.
/// Taking them out of the element lets the rest travel inline and the buffer
/// be fetched by content (S-26), and lets a buffer seen before be recognized
/// without encoding or hashing the whole element again (S-8).
fn take_large_fields(element: &mut Element, threshold: usize) -> Vec<(Vec<u32>, Bytes)> {
    let mut taken = Vec::new();
    let mut take = |path: Vec<u32>, data: &mut Bytes| {
        if data.len() > threshold {
            taken.push((path, std::mem::take(data)));
        }
    };
    match &mut element.r#type {
        Some(element::Type::Dataframe(frame)) => {
            if let Some(arrow) = &mut frame.arrow_data {
                take(vec![40, 1, 1], &mut arrow.data);
            }
        }
        Some(element::Type::Table(table)) => {
            if let Some(arrow) = &mut table.arrow_data {
                take(vec![39, 1, 1], &mut arrow.data);
            }
        }
        Some(element::Type::VegaLiteChart(chart)) => {
            if let Some(arrow) = &mut chart.data {
                take(vec![41, 2, 1], &mut arrow.data);
            }
            for (index, dataset) in chart.datasets.iter_mut().enumerate() {
                if let (Some(arrow), Ok(index)) = (&mut dataset.data, u32::try_from(index)) {
                    take(vec![41, 4, index, 2, 1], &mut arrow.data);
                }
            }
        }
        _ => {}
    }
    taken
}

/// Puts back what [`take_large_fields`] took, when the element travels whole.
fn restore_large_fields(element: &mut Element, taken: Vec<(Vec<u32>, Bytes)>) {
    for (path, data) in taken {
        let slot = match (&mut element.r#type, path.as_slice()) {
            (Some(element::Type::Dataframe(frame)), [40, 1, 1]) => {
                frame.arrow_data.as_mut().map(|a| &mut a.data)
            }
            (Some(element::Type::Table(table)), [39, 1, 1]) => {
                table.arrow_data.as_mut().map(|a| &mut a.data)
            }
            (Some(element::Type::VegaLiteChart(chart)), [41, 2, 1]) => {
                chart.data.as_mut().map(|a| &mut a.data)
            }
            (Some(element::Type::VegaLiteChart(chart)), [41, 4, index, 2, 1]) => chart
                .datasets
                .get_mut(to_usize(*index))
                .and_then(|set| set.data.as_mut())
                .map(|a| &mut a.data),
            _ => None,
        };
        if let Some(slot) = slot {
            *slot = data;
        }
    }
}

/// The kept keys of one run identity, packed into ranges as they come.
struct KeepRun {
    identity: Arc<RunIdentity>,
    keys: Vec<u64>,
    ranges: Vec<wire::KeyRange>,
}

impl KeepRun {
    fn wire(&self) -> wire::Keep {
        wire::Keep {
            keys: self.keys.clone(),
            ranges: self.ranges.clone(),
            run_id: self.identity.run_id.to_string(),
            fragment_id: self.identity.fragment_id.to_string(),
            active_script_hash: self.identity.active_script_hash.to_string(),
        }
    }

    #[expect(
        clippy::arithmetic_side_effects,
        reason = "an encoded length of what the session holds in memory, far below usize::MAX"
    )]
    fn wire_len(&self) -> usize {
        packed_len64(&self.keys)
            + self
                .ranges
                .iter()
                .map(|range| {
                    delimited_len(uint_field_len(range.first) + uint_field_len(range.last))
                })
                .sum::<usize>()
            + self.identity.wire_len()
    }
}

/// An operation as the journal holds it. A node's insertion or replacement
/// is the node as the tree stored it then, sharing its identities and bodies
/// with the page rather than carrying strings of its own; a kept element is
/// its key under the run's identity, which the entry packs with the run's
/// other keeps. The wire operation is built when a batch is composed or
/// replayed. A page of a thousand inserted texts journals a thousand
/// compact nodes, not a thousand wire nodes of several hundred bytes each.
enum Stored {
    Wire(Box<wire::Operation>),
    Node {
        replace: bool,
        path: Path,
        node: Box<NodeState>,
    },
    Kept(Arc<RunIdentity>, u64),
    Keep(Box<KeepRun>),
}

impl Stored {
    fn wire_op(change: Change) -> Self {
        Self::Wire(Box::new(op(change)))
    }

    fn node(replace: bool, path: &[u32], node: &NodeState) -> Self {
        Self::Node {
            replace,
            path: Path::from(path),
            node: Box::new(node.clone()),
        }
    }

    const fn is_keep(&self) -> bool {
        matches!(self, Self::Kept(..) | Self::Keep(_))
    }

    fn change(&self) -> Option<&Change> {
        match self {
            Self::Wire(operation) => operation.change.as_ref(),
            Self::Node { .. } | Self::Kept(..) | Self::Keep(_) => None,
        }
    }

    fn wire(&self, epoch: &str) -> wire::Operation {
        match self {
            Self::Wire(operation) => (**operation).clone(),
            Self::Node {
                replace,
                path,
                node,
            } => {
                let node = node.wire(path, epoch);
                op(if *replace {
                    Change::Replace(node)
                } else {
                    Change::Insert(node)
                })
            }
            Self::Kept(identity, key) => op(Change::Keep(wire::Keep {
                keys: vec![*key],
                ranges: vec![],
                run_id: identity.run_id.to_string(),
                fragment_id: identity.fragment_id.to_string(),
                active_script_hash: identity.active_script_hash.to_string(),
            })),
            Self::Keep(run) => op(Change::Keep(run.wire())),
        }
    }

    /// The encoded length of [`Self::wire`].
    #[expect(
        clippy::arithmetic_side_effects,
        reason = "an encoded length of what the session holds in memory, far below usize::MAX"
    )]
    fn wire_len(&self, epoch: &str) -> usize {
        match self {
            Self::Wire(operation) => operation.encoded_len(),
            Self::Node { path, node, .. } => delimited_len(node.wire_len(path, epoch)),
            Self::Kept(identity, key) => delimited_len(packed_len64(&[*key]) + identity.wire_len()),
            Self::Keep(run) => delimited_len(run.wire_len()),
        }
    }
}

struct LogEntry {
    version: u64,
    base_version: u64,
    operations: Vec<Stored>,
    at: u64,
    bytes: usize,
    wire_bytes: usize,
    cumulative_bytes: usize,
    pins: Vec<Arc<Blob>>,
}

impl LogEntry {
    fn update(&self, epoch: &str) -> wire::Update {
        wire::Update {
            revision: Some(wire::Revision {
                epoch: epoch.into(),
                version: self.version,
            }),
            base_version: self.base_version,
            operations: self
                .operations
                .iter()
                .map(|stored| stored.wire(epoch))
                .collect(),
        }
    }

    fn starts(&self) -> bool {
        self.operations
            .iter()
            .any(|stored| matches!(stored.change(), Some(Change::RunStarted(_))))
    }

    fn ends(&self) -> bool {
        self.operations
            .iter()
            .any(|stored| matches!(stored.change(), Some(Change::RunFinished(_))))
    }

    /// Whether the entry holds only what may follow a run's finish in its
    /// batch: the metadata and widget state that come after it.
    fn trailing(&self) -> bool {
        self.operations.iter().all(|stored| {
            matches!(
                stored.change(),
                Some(Change::Metadata(_) | Change::Widgets(_))
            )
        })
    }
}

/// The encoded length of an update's envelope: its revision in `epoch` at
/// `version`, and its base version.
const fn envelope_len(epoch: &str, version: u64, base_version: u64) -> usize {
    delimited_len(string_field_cost(epoch).saturating_add(uint_field_len(version)))
        .saturating_add(uint_field_len(base_version))
}

/// The journal entry still being written: the revisions committed since the
/// last sealed entry, as one update. A run of a thousand kept elements is
/// one `Keep` here, not a thousand entries each carrying the run's
/// identities; the entry is sealed where a batch may end (a run's start, an
/// effect, the idle status, a frame's worth of bytes) and whenever the log
/// is read for composing.
struct OpenEntry {
    base_version: u64,
    operations: Vec<Stored>,
    pins: Vec<Arc<Blob>>,
    pinned_bytes: usize,
    at: u64,
    /// An estimate of the encoded operations, kept per commit.
    bytes: usize,
}

impl OpenEntry {
    const fn cost(&self) -> usize {
        self.bytes
            .saturating_add(128)
            .saturating_add(self.pinned_bytes)
    }

    fn push(&mut self, stored: Stored, epoch: &str) {
        let (identity, keys, ranges) = match stored {
            Stored::Kept(identity, key) => (identity, vec![key], Vec::new()),
            Stored::Keep(run) => (run.identity, run.keys, run.ranges),
            other @ (Stored::Wire(_) | Stored::Node { .. }) => {
                self.bytes = self
                    .bytes
                    .saturating_add(delimited_len(other.wire_len(epoch)));
                self.operations.push(other);
                return;
            }
        };
        if let Some(Stored::Keep(previous)) = self.operations.last_mut()
            && previous.identity == identity
        {
            // Ten bytes a key, at most, and two keys a range.
            self.bytes = self.bytes.saturating_add(
                keys.len()
                    .saturating_add(ranges.len().saturating_mul(2))
                    .saturating_mul(10),
            );
            extend_keep(previous, &keys, &ranges);
        } else {
            let run = Box::new(KeepRun {
                identity,
                keys,
                ranges,
            });
            self.bytes = self.bytes.saturating_add(delimited_len(run.wire_len()));
            self.operations.push(Stored::Keep(run));
        }
    }
}

/// An open entry is sealed once it holds this many estimated bytes, so that
/// no entry outgrows the frame a connection may send it in.
const SEAL_BYTES: usize = 32 * 1024;

fn pack_keep(keys: &mut Vec<u64>, ranges: &mut Vec<wire::KeyRange>) {
    keys.sort_unstable();
    keys.dedup();
    let mut singles = Vec::new();
    for run in keys.chunk_by(|a, b| a.checked_add(1) == Some(*b)) {
        if let [first, .., last] = run
            && run.len() >= 4
        {
            ranges.push(wire::KeyRange {
                first: *first,
                last: *last,
            });
        } else {
            singles.extend_from_slice(run);
        }
    }
    // A script may revisit a placeholder or a whole block in one batch.
    // Incrementally packed ranges must remain a set, just like `keys`, or
    // duplicate renewals could exceed the browser's node-count limit.
    ranges.sort_unstable_by_key(|range| range.first);
    ranges.dedup_by(|next, previous| {
        if next.first <= previous.last.saturating_add(1) {
            previous.last = previous.last.max(next.last);
            true
        } else {
            false
        }
    });
    let mut ranges = ranges.iter();
    let mut range = ranges.next();
    singles.retain(|key| {
        while range.is_some_and(|range| range.last < *key) {
            range = ranges.next();
        }
        range.is_none_or(|range| range.first > *key)
    });
    *keys = singles;
}

fn same_keep(previous: &wire::Keep, next: &wire::Keep) -> bool {
    previous.run_id == next.run_id
        && previous.fragment_id == next.fragment_id
        && previous.active_script_hash == next.active_script_hash
}

/// Compact the usual ascending output as it arrives, without retaining one
/// integer per unchanged node until the journal is sealed. Out-of-order keys
/// remain valid and are normalized by `pack_keep` at the boundary.
fn extend_keep(previous: &mut KeepRun, keys: &[u64], ranges: &[wire::KeyRange]) {
    for &key in keys {
        if let Some(range) = previous.ranges.last_mut()
            && range.last.checked_add(1) == Some(key)
        {
            range.last = key;
        } else if let [.., first, second, third] = previous.keys.as_slice()
            && first.checked_add(1) == Some(*second)
            && second.checked_add(1) == Some(*third)
            && third.checked_add(1) == Some(key)
        {
            previous.ranges.push(wire::KeyRange {
                first: *first,
                last: key,
            });
            // The pattern above matched three keys at least.
            previous
                .keys
                .truncate(previous.keys.len().saturating_sub(3));
        } else {
            previous.keys.push(key);
        }
    }
    previous.ranges.extend_from_slice(ranges);
}

/// Content pins make a concurrently streamed snapshot independent of later
/// page changes and log eviction. Dropping it releases those references.
#[expect(
    clippy::partial_pub_fields,
    reason = "the snapshot is public, the pins are the lease's"
)]
pub struct SnapshotLease {
    pub snapshot: wire::Snapshot,
    pins: Vec<Arc<Blob>>,
}

impl std::fmt::Debug for SnapshotLease {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SnapshotLease")
            .field("revision", &self.snapshot.revision)
            .field("nodes", &self.snapshot.nodes.len())
            .field("pins", &self.pins.len())
            .finish()
    }
}

impl SnapshotLease {
    /// Callers must retain the lease until the staged transfer is committed.
    #[must_use]
    pub fn payload(&self, hash: &str) -> Option<Arc<Blob>> {
        self.pins.iter().find(|blob| blob.hash == hash).cloned()
    }

    pub fn payloads(&self) -> impl Iterator<Item = &Arc<Blob>> {
        self.pins.iter()
    }
}

/// Authoritative state and bounded replay history. Inputs are the unchanged
/// script output stream; no `RefHash` is accepted because it is not page state.
pub struct ReplicatedSession {
    epoch: String,
    version: u64,
    next_key: u64,
    // B-tree pages reserve several unused value slots. Keep those slots small
    // rather than reserving a full protobuf node (hundreds of bytes) in each.
    nodes: BTreeMap<Path, Box<StoredNode>>,
    metadata: BTreeMap<(u32, String), wire::Metadata>,
    run: Option<Arc<wire::RunStarted>>,
    running: bool,
    last_status: i32,
    runtime_ready: bool,
    widgets: WidgetStates,
    /// The revision at which the retained widget state last changed.
    widgets_version: u64,
    /// The revision at which the browser last learned that no script runs
    /// (the idle session status after a run's finish): a connection flushes
    /// its batch at one without waiting for the batching delay.
    boundary_version: u64,
    /// The last revision that changed what the browser shows: anything but
    /// a `Keep`. A batch of keeps alone waits longer than the batching
    /// delay (S-12): it renews run identities the browser needs only once a
    /// run has lasted, and sending it is a frame and a render for nothing
    /// visible.
    visible_version: u64,
    logical_bytes: usize,
    /// The part of `logical_bytes` that is referenced bodies: counted in the
    /// state budget, held once by the content store, and so not multiplied
    /// in the accounted memory of a session.
    payload_bytes: usize,
    log: VecDeque<LogEntry>,
    log_bytes: usize,
    open: Option<OpenEntry>,
    paths_dirty: bool,
    limits: wire::Limits,
    store: Arc<ContentStore>,
    effects: Effects,
    /// The bodies of pending effects larger than `inline_bytes`, by effect
    /// sequence: the journal keeps them whole, the browser fetches them by
    /// reference, as it does a node's (S-26).
    effect_pins: VecDeque<(u64, Arc<Blob>)>,
    /// Active blob references held by nodes, log entries, open entries, or
    /// effect pins, by hash, for $O(1)$ authorization lookups.
    blobs: HashMap<String, (Weak<Blob>, usize)>,
    /// Active lazy dataframe registrations by node key: `(generation, source_id)`.
    lazy_sources: HashMap<u64, (u64, Box<str>)>,
    interner: Interner,
    /// A single output's scratch allocation, capped independently of page size.
    operations: Vec<Stored>,
}

impl std::fmt::Debug for ReplicatedSession {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ReplicatedSession")
            .field("epoch", &self.epoch)
            .field("version", &self.version)
            .field("nodes", &self.nodes.len())
            .field("logical_bytes", &self.logical_bytes)
            .field("log_entries", &self.log.len())
            .field("log_bytes", &self.log_bytes)
            .finish_non_exhaustive()
    }
}

impl ReplicatedSession {
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for an empty or overlong epoch, or limits
    /// that leave no room for a page.
    pub fn new(
        epoch: String,
        limits: wire::Limits,
        store: Arc<ContentStore>,
    ) -> Result<Self, Error> {
        if epoch.is_empty()
            || epoch.len() > 128
            || limits.max_nodes == 0
            || limits.max_path_depth < 2
            || limits.state_bytes == 0
        {
            return Err(Error::InvalidMessage);
        }
        let mut effects = Effects::new(&limits);
        effects.set_epoch(&epoch)?;
        Ok(Self {
            epoch,
            version: 0,
            next_key: 1,
            nodes: BTreeMap::new(),
            metadata: BTreeMap::new(),
            run: None,
            running: false,
            last_status: 0,
            runtime_ready: false,
            widgets: WidgetStates::default(),
            widgets_version: 0,
            boundary_version: 0,
            visible_version: 0,
            payload_bytes: 0,
            logical_bytes: 0,
            log: VecDeque::new(),
            log_bytes: 0,
            open: None,
            paths_dirty: false,
            effects,
            effect_pins: VecDeque::new(),
            blobs: HashMap::new(),
            lazy_sources: HashMap::new(),
            limits,
            store,
            interner: Interner::default(),
            operations: Vec::new(),
        })
    }

    #[must_use]
    pub fn revision(&self) -> wire::Revision {
        wire::Revision {
            epoch: self.epoch.clone(),
            version: self.version,
        }
    }

    #[must_use]
    pub const fn logical_bytes(&self) -> usize {
        self.logical_bytes
    }

    /// The bytes of referenced bodies within `logical_bytes`.
    #[must_use]
    pub const fn payload_bytes(&self) -> usize {
        self.payload_bytes
    }

    /// The revision at which the browser last learned that the script is
    /// idle; batching waits no longer than that.
    #[must_use]
    pub const fn boundary_version(&self) -> u64 {
        self.boundary_version
    }

    /// The last revision with a change the browser shows: anything but a
    /// `Keep`. A connection whose sent version is at or past it has only
    /// keeps pending, which wait for the keep delay rather than the batch
    /// delay.
    #[must_use]
    pub const fn visible_version(&self) -> u64 {
        self.visible_version
    }

    /// The journal's retained bytes, the entry being written included.
    #[must_use]
    pub fn log_bytes(&self) -> usize {
        self.log_bytes
            .saturating_add(self.open.as_ref().map_or(0, OpenEntry::cost))
    }

    #[must_use]
    pub fn node_count(&self) -> usize {
        self.nodes.len()
    }

    #[must_use]
    pub const fn runtime_ready(&self) -> bool {
        self.runtime_ready
    }

    /// Durable state can retain its revision, but restoring bytes never proves
    /// that callbacks, fragments and lazy sources exist in the new runtime.
    /// The caller must authenticate the checkpoint and fence its previous owner.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] and [`Error::InvalidPath`] for a snapshot or
    /// journal that is not consistent, or a payload `payload` does not give
    /// back as referenced; [`Error::ResourceExhausted`] beyond the limits.
    #[expect(
        clippy::too_many_lines,
        reason = "the checks of a snapshot, node by node, read in the order they run"
    )]
    #[expect(
        clippy::map_err_ignore,
        reason = "errors are bounded codes that carry no data"
    )]
    pub fn restore(
        mut snapshot: wire::Snapshot,
        journal: wire::EffectJournal,
        limits: wire::Limits,
        store: Arc<ContentStore>,
        mut payload: impl FnMut(&str) -> Option<Bytes>,
    ) -> Result<Self, Error> {
        if snapshot.protocol_version != 1
            || to_u64(snapshot.encoded_len()) > limits.snapshot_bytes
            || snapshot.nodes.len() > to_usize(limits.max_nodes)
            || !snapshot.effects.is_empty()
            || !snapshot.outcomes.is_empty()
        {
            return Err(Error::InvalidMessage);
        }
        let revision = snapshot.revision.take().ok_or(Error::InvalidMessage)?;
        let mut result = Self::new(revision.epoch, limits, store)?;
        result.version = revision.version;
        result.effects = Effects::restore(journal, &limits)?;
        result.effects.set_epoch(&result.epoch)?;
        for effect in result.effects.unhandled() {
            if let Some(data) = effect.operation.as_ref().and_then(effect_body)
                && data.len() > to_usize(limits.inline_bytes)
            {
                let blob = result.store.intern(data.clone())?;
                pin_blob(&mut result.blobs, &blob);
                result.effect_pins.push_back((effect.seq, blob));
            }
        }
        if result
            .effects
            .pending(result.effects.handled())?
            .iter()
            .any(|e| e.after_version > revision.version)
        {
            return Err(Error::InvalidMessage);
        }
        let mut keys = BTreeSet::new();
        snapshot.nodes.sort_by(|a, b| a.path.cmp(&b.path));
        for wire in snapshot.nodes {
            let path = &wire.path;
            if wire.key == 0
                || !keys.insert(wire.key)
                || wire.generation == 0
                || path.len() < 2
                || path.len() > to_usize(limits.max_path_depth)
                || path.first().is_some_and(|section| *section > 3)
                || path.iter().skip(1).any(|i| *i >= limits.max_nodes)
                || result.nodes.contains_key(path.as_slice())
            {
                return Err(Error::InvalidPath);
            }
            for parent in ancestor_paths(path) {
                if result.nodes.get(parent).is_none_or(|n| n.block.is_none()) {
                    return Err(Error::InvalidPath);
                }
            }
            if path.last().is_some_and(|last| *last != 0) {
                let mut previous = path.clone();
                if let Some(last) = previous.last_mut() {
                    *last = last.saturating_sub(1);
                }
                if !result.nodes.contains_key(previous.as_slice()) {
                    return Err(Error::InvalidPath);
                }
            }
            let mut block = None;
            let mut widget_id = None;
            let mut lazy_source_id = None;
            let mut form_id = None;
            let mut field_payloads = Vec::new();
            let content = if let Some(content) = &wire.content {
                let bytes = if content.payloads.is_empty() {
                    content.data.clone()
                } else if content.data.is_empty() {
                    // The whole content, fetched apart.
                    let [reference] = content.payloads.as_slice() else {
                        return Err(Error::InvalidMessage);
                    };
                    if !reference.field_path.is_empty()
                        || reference.hash != content.hash
                        || reference.size > limits.state_bytes
                    {
                        return Err(Error::InvalidMessage);
                    }
                    let bytes = payload(&reference.hash).ok_or(Error::InvalidMessage)?;
                    if to_u64(bytes.len()) != reference.size {
                        return Err(Error::InvalidMessage);
                    }
                    bytes
                } else {
                    // Inline content whose large fields are fetched apart.
                    if content.payloads.len() > 64 {
                        return Err(Error::InvalidMessage);
                    }
                    for reference in &content.payloads {
                        if reference.field_path.is_empty()
                            || reference.field_path.len() > 8
                            || reference.size > limits.state_bytes
                        {
                            return Err(Error::InvalidMessage);
                        }
                        let bytes = payload(&reference.hash).ok_or(Error::InvalidMessage)?;
                        if to_u64(bytes.len()) != reference.size
                            || blake3::hash(&bytes).to_hex().as_str() != reference.hash
                        {
                            return Err(Error::InvalidMessage);
                        }
                        field_payloads.push(result.store.intern(bytes)?);
                    }
                    content.data.clone()
                };
                if to_u64(bytes.len()) > limits.state_bytes
                    || blake3::hash(&bytes).to_hex().as_str() != content.hash
                {
                    return Err(Error::InvalidMessage);
                }
                match wire::content::Kind::try_from(content.kind)
                    .map_err(|_| Error::InvalidMessage)?
                {
                    wire::content::Kind::Block => {
                        let value =
                            Block::decode(bytes.clone()).map_err(|_| Error::InvalidMessage)?;
                        if block_has_effect(&value) {
                            return Err(Error::InvalidMessage);
                        }
                        widget_id = crate::widgets::block_id(&value).map(Box::from);
                        block = Some(BlockShape::of(&value));
                    }
                    wire::content::Kind::Element => {
                        let element =
                            Element::decode(bytes.clone()).map_err(|_| Error::InvalidMessage)?;
                        widget_id = crate::widgets::element_id(&element).map(Box::from);
                        lazy_source_id = lazy_source(&element);
                        form_id = crate::widgets::form_id(&element).map(Box::from);
                        if element_has_effect(&element) {
                            return Err(Error::InvalidMessage);
                        }
                    }
                }
                Some(result.store.intern(bytes)?)
            } else {
                None
            };
            if !wire.transients.is_empty() {
                blitnoi_proto::Transient::decode(wire.transients.clone())
                    .map_err(|_| Error::InvalidMessage)?;
            }
            result.next_key = result
                .next_key
                .max(wire.key.checked_add(1).ok_or(Error::RevisionExhausted)?);
            let (kind, external, field_paths) = wire.content.as_ref().map_or_else(
                || (0, false, Vec::new()),
                |wire_content| {
                    (
                        wire_content.kind,
                        wire_content.data.is_empty(),
                        wire_content
                            .payloads
                            .iter()
                            .map(|reference| reference.field_path.clone())
                            .collect::<Vec<_>>(),
                    )
                },
            );
            let external = external && content.is_some();
            let transients = (!wire.transients.is_empty()).then(|| {
                Box::new(Transients {
                    elements: wire.transients.clone(),
                    identity: result.interner.intern(
                        &wire.transient_run_id,
                        &wire.transient_fragment_id,
                        &wire.transient_active_script_hash,
                    ),
                })
            });
            let node = StoredNode {
                state: NodeState {
                    key: wire.key,
                    generation: wire.generation,
                    identity: result.interner.intern(
                        &wire.run_id,
                        &wire.fragment_id,
                        &wire.active_script_hash,
                    ),
                    content,
                    kind,
                    external,
                    payloads: if external {
                        Box::default()
                    } else {
                        field_paths.into_iter().zip(field_payloads).collect()
                    },
                    transients,
                },
                block,
                toast: false,
                widget_id,
                lazy_source_id,
                form_id,
            };
            let cost = node.cost(&wire.path, &result.epoch);
            result.check_cost(0, cost)?;
            result.logical_bytes = result.logical_bytes.saturating_add(cost);
            result.payload_bytes = result.payload_bytes.saturating_add(node.payload_cost());
            pin_node(&mut result.blobs, &node.state);
            sync_lazy_source(&mut result.lazy_sources, &node);
            result.nodes.insert(Path::from(wire.path), Box::new(node));
        }
        let mut unused = Vec::new();
        for metadata in snapshot.metadata {
            if !stateful(metadata.kind) {
                return Err(Error::InvalidMessage);
            }
            let key = (
                metadata.kind,
                if metadata.kind == 22 {
                    String::new()
                } else {
                    metadata.key.clone()
                },
            );
            if result.metadata.contains_key(&key) {
                return Err(Error::InvalidMessage);
            }
            result.set_metadata(metadata, &mut unused)?;
        }
        result.widgets = snapshot.widgets.unwrap_or_default();
        crate::widgets::clear_triggers(&mut result.widgets);
        result.widgets_version = result.version;
        result.visible_version = result.version;
        result.run = snapshot.run.map(Arc::new);
        let extra = crate::widgets::retained_bytes(&result.widgets)
            .saturating_add(result.run.as_ref().map_or(0, |run| metadata_cost(&**run)));
        result.check_cost(0, extra)?;
        result.logical_bytes = result.logical_bytes.saturating_add(extra);
        result.last_status = snapshot.last_status;
        // No state is produced until a recovery run is explicitly scheduled.
        result.running = false;
        result.runtime_ready = false;
        Ok(result)
    }

    /// A lost runtime starts a new state/effect incarnation. Retained effects
    /// preserve their source epoch, so a browser can deduplicate their replay.
    ///
    /// # Errors
    ///
    /// [`Error::ResourceExhausted`] when the longer epoch takes the page
    /// beyond its limits, and [`Error::InvalidMessage`] for an empty or
    /// overlong epoch.
    pub fn reincarnate(&mut self, epoch: String) -> Result<(), Error> {
        // Payload URLs carry the epoch: the page's cost follows its length.
        let references: usize = self
            .nodes
            .values()
            .map(|node| {
                if node.external {
                    1
                } else {
                    node.payloads.len()
                }
            })
            .sum();
        let growth = references.saturating_mul(epoch.len().saturating_sub(self.epoch.len()));
        self.check_cost(0, growth)?;
        self.effects.set_epoch(&epoch)?;
        let before: usize = self
            .nodes
            .iter()
            .map(|(path, node)| node.cost(path, &self.epoch))
            .sum();
        self.epoch = epoch;
        let after: usize = self
            .nodes
            .iter()
            .map(|(path, node)| node.cost(path, &self.epoch))
            .sum();
        self.logical_bytes = recount(self.logical_bytes, before, after);
        self.clear_log_and_open();
        Ok(())
    }

    #[must_use]
    pub fn effect_checkpoint(&self) -> wire::EffectJournal {
        self.effects.checkpoint()
    }

    /// # Errors
    ///
    /// Those of [`Effects::pending`].
    pub fn effects(&self, after: u64) -> Result<Vec<wire::Effect>, Error> {
        let mut effects = self.effects.pending(after)?;
        for effect in &mut effects {
            if let Some((_, blob)) = self.effect_pins.iter().find(|(seq, _)| *seq == effect.seq)
                && let Some(operation) = effect.operation.as_mut()
            {
                send_apart(operation, blob, &self.epoch);
            }
        }
        Ok(effects)
    }

    /// The first effect after `after`, if any, as retained: its version
    /// tells whether it is due before [`Self::outgoing_effect`] copies it.
    ///
    /// # Errors
    ///
    /// Those of [`Effects::next`].
    pub fn next_effect(&self, after: u64) -> Result<Option<&wire::Effect>, Error> {
        self.effects.next(after)
    }

    /// `effect` as sent, its content referenced apart when it was pinned.
    #[must_use]
    pub fn outgoing_effect(&self, effect: &wire::Effect) -> wire::Effect {
        let mut effect = effect.clone();
        if let Some((_, blob)) = self.effect_pins.iter().find(|(seq, _)| *seq == effect.seq)
            && let Some(operation) = effect.operation.as_mut()
        {
            send_apart(operation, blob, &self.epoch);
        }
        effect
    }

    /// # Errors
    ///
    /// Those of [`Effects::acknowledge`].
    pub fn acknowledge_effects(&mut self, cursor: u64) -> Result<(), Error> {
        self.effects.acknowledge(cursor)?;
        for (_, blob) in self.effect_pins.iter().filter(|(seq, _)| *seq <= cursor) {
            unpin_blob(&mut self.blobs, blob);
        }
        self.effect_pins.retain(|(seq, _)| *seq > cursor);
        Ok(())
    }

    #[must_use]
    pub const fn effect_bytes(&self) -> usize {
        self.effects.retained_bytes()
    }

    #[must_use]
    pub const fn handled_effect(&self) -> u64 {
        self.effects.handled()
    }

    /// A rebuilt runtime may have removed widgets visible in its checkpoint.
    /// Reject such captured interactions explicitly instead of silently dropping
    /// their callbacks in the Python runner.
    #[must_use]
    pub fn contains_widgets(&self, states: &WidgetStates) -> bool {
        let ids: BTreeSet<_> = self
            .nodes
            .values()
            .filter_map(|node| node.widget_id.as_deref())
            .collect();
        states
            .widgets
            .iter()
            .all(|widget| ids.contains(widget.id.as_str()))
    }

    /// Retained interaction values and assignments, without element defaults.
    #[must_use]
    pub const fn widget_states(&self) -> &WidgetStates {
        &self.widgets
    }

    /// The complete widget state a `WidgetPatch` describes, when the browser's
    /// base revision holds the retained widget state it was computed against
    /// (S-20): the state is unchanged since `base`, in this epoch.
    #[expect(
        clippy::suspicious_operation_groupings,
        reason = "the epoch and the version are two checks, not one comparison"
    )]
    #[must_use]
    pub fn patched_widgets(
        &self,
        base: Option<&wire::Revision>,
        changes: Vec<WidgetState>,
        removals: &[String],
    ) -> Option<WidgetStates> {
        let base = base?;
        if base.epoch != self.epoch || base.version < self.widgets_version {
            return None;
        }
        // Indexed: a large page patches thousands of widgets under the
        // session's lock.
        let replaced: HashSet<&str> = removals
            .iter()
            .map(String::as_str)
            .chain(changes.iter().map(|change| change.id.as_str()))
            .collect();
        let mut widgets: Vec<WidgetState> = self
            .widgets
            .widgets
            .iter()
            .filter(|state| !replaced.contains(state.id.as_str()))
            .cloned()
            .collect();
        widgets.extend(changes);
        Some(WidgetStates { widgets })
    }

    /// Replace the retained widget state, as a revision of its own.
    ///
    /// # Errors
    ///
    /// [`Error::RevisionExhausted`] when the versions run out, and
    /// [`Error::ResourceExhausted`] when the state takes the page beyond its
    /// limits.
    pub fn set_widgets(
        &mut self,
        mut widgets: WidgetStates,
        now: u64,
    ) -> Result<Option<wire::Update>, Error> {
        crate::widgets::clear_triggers(&mut widgets);
        if widgets == self.widgets {
            return Ok(None);
        }
        let next_version = self
            .version
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        let old = crate::widgets::retained_bytes(&self.widgets);
        let new = crate::widgets::retained_bytes(&widgets);
        self.check_cost(old, new)?;
        self.logical_bytes = recount(self.logical_bytes, old, new);
        self.widgets = widgets.clone();
        self.widgets_version = next_version;
        Ok(self.commit::<true>(vec![Stored::wire_op(Change::Widgets(widgets))], vec![], now))
    }

    /// Apply one output atomically with respect to revision/log publication.
    /// Failed size/path checks leave the page and revision unchanged.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] and [`Error::InvalidPath`] for an output that
    /// does not fit the page, [`Error::ResourceExhausted`] beyond the limits,
    /// and [`Error::RevisionExhausted`] when the versions run out.
    ///
    /// # Panics
    ///
    /// Never: the effects' capacity is reserved before the page changes.
    pub fn ingest(&mut self, message: ForwardMsg, now: u64) -> Result<Option<wire::Update>, Error> {
        self.ingest_inner::<true>(message, now)
    }

    /// Apply output directly to the replay journal without building a second
    /// owned update for the caller. Live connections read that journal.
    ///
    /// # Errors
    ///
    /// The same validation and budget errors as [`Self::ingest`].
    pub fn ingest_live(&mut self, message: ForwardMsg, now: u64) -> Result<(), Error> {
        self.ingest_inner::<false>(message, now).map(|_| ())
    }

    #[expect(
        clippy::too_many_lines,
        reason = "the steps of an output, read in the order they run"
    )]
    #[expect(
        clippy::map_err_ignore,
        reason = "errors are bounded codes that carry no data"
    )]
    fn ingest_inner<const RETURN_UPDATE: bool>(
        &mut self,
        mut message: ForwardMsg,
        now: u64,
    ) -> Result<Option<wire::Update>, Error> {
        if self.version == u64::MAX {
            return Err(Error::RevisionExhausted);
        }
        // A run's start begins a journal entry of its own: a batch holds at
        // most one run's start, at its front.
        let started = matches!(message.r#type, Some(forward_msg::Type::NewSession(_)));
        if started {
            self.seal();
        }
        let mut operations = if RETURN_UPDATE {
            Vec::new()
        } else {
            std::mem::take(&mut self.operations)
        };
        let mut pins = Vec::new();
        let mut effects = Vec::new();
        // Reserve the entire effect envelope before changing page state. The
        // conservative overhead includes node identity and journal metadata.
        let effect_count = usize::from(message.blitnoi_client_storage.is_some())
            .saturating_add(usize::from(message.r#type.as_ref().is_some_and(is_effect)));
        if effect_count != 0 {
            let anchor = message
                .metadata
                .as_ref()
                .and_then(|m| self.nodes.get(m.delta_path.as_slice()).map(|n| (m, n)))
                .map_or(0, |(m, n)| n.wire_len(&m.delta_path, &self.epoch));
            let run = self.run.as_ref().map_or(0, |run| run.encoded_len());
            self.effects.reserve_check(
                effect_count,
                message
                    .encoded_len()
                    .saturating_mul(2)
                    .saturating_add(anchor)
                    .saturating_add(run)
                    .saturating_add(effect_count.saturating_mul(2048)),
            )?;
            // Other effects than an element's or a block's travel inline: one
            // that cannot fit a frame is the run's failure, refused here.
            let inline = if matches!(message.r#type, Some(forward_msg::Type::Delta(_))) {
                message
                    .blitnoi_client_storage
                    .as_ref()
                    .map_or(0, Message::encoded_len)
            } else {
                message.encoded_len()
            };
            if inline.saturating_add(EFFECT_ENVELOPE) > to_usize(self.limits.frame_bytes) {
                return Err(Error::ResourceExhausted);
            }
        }
        // The metadata's strings are the message's own: moved, not copied.
        let (delta_path, active, run) = message.metadata.take().map_or_else(
            || (None, String::new(), None),
            |meta| (Some(meta.delta_path), meta.active_script_hash, meta.run),
        );
        // Extension state must travel even on a message without a payload.
        // Reserve its size before mutating the main payload.
        let extensions: Vec<_> = [
            (1002, message.blitnoi_texts),
            (1003, message.blitnoi_client_storage),
        ]
        .into_iter()
        .filter_map(|(kind, text)| {
            text.map(|text| wire::Metadata {
                kind,
                data: Bytes::from(text),
                active_script_hash: active.clone(),
                key: String::new(),
            })
        })
        .collect();
        let widget_update = match message.r#type.as_ref() {
            Some(forward_msg::Type::Delta(delta)) => match delta.r#type.as_ref() {
                Some(delta::Type::NewElement(element)) => {
                    crate::widgets::assignment(element).map(|assignment| {
                        let mut widgets = self.widgets.clone();
                        if let Some(existing) = widgets
                            .widgets
                            .iter_mut()
                            .find(|value| value.id == assignment.id)
                        {
                            *existing = assignment;
                        } else {
                            widgets.widgets.push(assignment);
                        }
                        widgets
                    })
                }
                Some(delta::Type::AddBlock(block))
                    if block.blitnoi_form_clear.is_some_and(|counter| counter != 0) =>
                {
                    let Some(blitnoi_proto::block::Type::Form(form)) = block.r#type.as_ref() else {
                        return Err(Error::InvalidMessage);
                    };
                    let mut widgets = self.widgets.clone();
                    for node in self.nodes.values().filter(|node| {
                        node.widget_id.is_some()
                            && node.block.is_none()
                            && node.form_id.as_deref() == Some(form.form_id.as_str())
                    }) {
                        let Some(blob) = &node.content else {
                            continue;
                        };
                        let element = Element::decode(blob.bytes.clone())
                            .map_err(|_| Error::InvalidMessage)?;
                        if let Some(value) = crate::widgets::initial(&element) {
                            if let Some(existing) = widgets
                                .widgets
                                .iter_mut()
                                .find(|widget| widget.id == value.id)
                            {
                                *existing = value;
                            } else {
                                widgets.widgets.push(value);
                            }
                        }
                    }
                    Some(widgets)
                }
                _ => None,
            },
            _ => None,
        };
        let widget_reserve = widget_update.as_ref().map_or(0, |widgets| {
            crate::widgets::retained_bytes(widgets)
                .saturating_sub(crate::widgets::retained_bytes(&self.widgets))
        });
        let reserve = widget_reserve.saturating_add(
            extensions
                .iter()
                .filter(|m| m.kind == 1002)
                .map(|m| {
                    let old = self
                        .metadata
                        .get(&(m.kind, m.key.clone()))
                        .map_or(0, metadata_cost);
                    metadata_cost(m).saturating_sub(old)
                })
                .sum::<usize>(),
        );
        self.check_cost(0, reserve)?;
        let state_limit = self.limits.state_bytes;
        // check_cost held the reserve within the limit.
        self.limits.state_bytes = state_limit.saturating_sub(to_u64(reserve));
        let result = (|| {
            match message.r#type {
                Some(forward_msg::Type::Delta(delta)) => {
                    let path = delta_path.ok_or(Error::InvalidPath)?;
                    self.delta(
                        path,
                        delta,
                        &active,
                        &mut operations,
                        &mut pins,
                        &mut effects,
                    )?;
                }
                Some(forward_msg::Type::NewSession(session)) => {
                    self.start(&session, run.unwrap_or_default(), &active, &mut operations)?;
                }
                Some(forward_msg::Type::ScriptFinished(status)) => {
                    self.finish(status, &mut operations)?;
                }
                Some(forward_msg::Type::RefHash(_)) => return Err(Error::InvalidMessage),
                Some(forward_msg::Type::HeartbeatAck(_)) | None => {}
                Some(kind) => {
                    self.ingest_metadata(kind, &active, &mut operations)?;
                }
            }
            Ok(())
        })();
        self.limits.state_bytes = state_limit;
        result?;
        for extension in extensions {
            self.set_metadata(extension, &mut operations)?;
        }
        if let Some(widgets) = widget_update
            && widgets != self.widgets
        {
            self.logical_bytes = recount(
                self.logical_bytes,
                crate::widgets::retained_bytes(&self.widgets),
                crate::widgets::retained_bytes(&widgets),
            );
            self.widgets = widgets.clone();
            // The output was refused above when the revisions ran out.
            self.widgets_version = self.version.saturating_add(1);
            operations.push(Stored::wire_op(Change::Widgets(widgets)));
        }
        operations.retain(|stored| {
            if let Stored::Wire(operation) = stored
                && let Some(Change::Metadata(metadata)) = operation.change.as_ref()
                && !stateful(metadata.kind)
            {
                effects.push(((**operation).clone(), matches!(metadata.kind, 18), None));
                false
            } else {
                true
            }
        });
        if operations.is_empty() && effects.is_empty() {
            return Ok(None);
        }
        // The idle status follows every run's finish: the batch that carries
        // it is flushed at once (S-12), so a quick run reaches the browser as
        // one frame, from its start to its finish.
        let idle = operations.iter().any(|stored| {
            matches!(stored.change(), Some(Change::Metadata(metadata))
                if metadata.kind == 9
                    && blitnoi_proto::SessionStatus::decode(metadata.data.clone())
                        .is_ok_and(|status| !status.script_is_running))
        });
        let barrier = !effects.is_empty();
        for (operation, ephemeral, apart) in effects {
            #[expect(
                clippy::expect_used,
                clippy::unwrap_in_result,
                reason = "the effects' capacity is reserved before the page changes"
            )]
            let effect = self
                .effects
                .append(
                    self.version.saturating_add(1),
                    operation,
                    String::new(),
                    ephemeral.then(|| now.saturating_add(u64::from(self.limits.effect_age_ms))),
                )
                .expect("effect capacity reserved before mutation");
            if let Some(blob) = apart {
                pin_blob(&mut self.blobs, &blob);
                self.effect_pins.push_back((effect.seq, blob));
            }
        }
        let update = self.commit::<RETURN_UPDATE>(operations, pins, now);
        if idle {
            self.boundary_version = self.version;
        }
        // An effect's barrier and the idle status are where batches end; a
        // run's start is an entry of its own, sent ahead of content that
        // cannot share its frame.
        if barrier || idle || started {
            self.seal();
        }
        Ok(update)
    }

    fn clear_log_and_open(&mut self) {
        if let Some(open) = self.open.take() {
            for blob in &open.pins {
                unpin_blob(&mut self.blobs, blob);
            }
        }
        for entry in self.log.drain(..) {
            for blob in &entry.pins {
                unpin_blob(&mut self.blobs, blob);
            }
        }
        self.log = VecDeque::new();
        self.log_bytes = 0;
    }

    /// Seals the journal entry being written, so that the revision reached
    /// can be a batch's base: before the log is composed or replayed, where
    /// a connection learns the current revision, and at the barriers above.
    pub fn seal(&mut self) {
        let Some(mut open) = self.open.take() else {
            return;
        };
        for stored in &mut open.operations {
            if let Stored::Keep(run) = stored {
                pack_keep(&mut run.keys, &mut run.ranges);
            }
        }
        // A log entry weighs what it retains: its encoded update and the
        // payload bodies it pins, which would otherwise outlive their
        // replacement for the log's age (S-22, R-13). Large individual
        // updates remain valid but cannot pin an oversized replay entry.
        // Clients behind this gap resynchronize by snapshot.
        let wire_bytes = envelope_len(&self.epoch, self.version, open.base_version).saturating_add(
            open.operations
                .iter()
                .map(|stored| delimited_len(stored.wire_len(&self.epoch)))
                .sum::<usize>(),
        );
        let bytes = wire_bytes
            .saturating_add(128)
            .saturating_add(open.pinned_bytes);
        if to_u64(bytes) <= self.limits.log_bytes {
            // Wrapping prefix sums are safe: a difference spans at most the
            // bounded retained log, even after the lifetime counter wraps.
            let cumulative_bytes = self
                .log
                .back()
                .map_or(0, |entry| entry.cumulative_bytes)
                .wrapping_add(bytes);
            self.log_bytes = self.log_bytes.saturating_add(bytes);
            self.log.push_back(LogEntry {
                version: self.version,
                base_version: open.base_version,
                operations: open.operations,
                at: open.at,
                bytes,
                wire_bytes,
                cumulative_bytes,
                pins: open.pins,
            });
        } else {
            for blob in &open.pins {
                unpin_blob(&mut self.blobs, blob);
            }
            self.clear_log_and_open();
        }
        self.expire_log(open.at);
    }

    fn commit<const RETURN_UPDATE: bool>(
        &mut self,
        mut operations: Vec<Stored>,
        pins: Vec<Arc<Blob>>,
        now: u64,
    ) -> Option<wire::Update> {
        let base_version = self.version;
        // The callers refuse an output once the revisions run out.
        self.version = self.version.saturating_add(1);
        if operations.iter().any(|stored| !stored.is_keep()) {
            self.visible_version = self.version;
        }
        // The estimate starts with the update's envelope (its revision, the
        // epoch included, and its base version), which the sealed entry's
        // encoding carries: the sealed cost must not exceed the estimate the
        // lease was reserved for.
        let envelope = self
            .epoch
            .len()
            .saturating_add(4)
            .saturating_add(prost::encoding::encoded_len_varint(u64::MAX).saturating_mul(2));
        let epoch = &self.epoch;
        for blob in &pins {
            pin_blob(&mut self.blobs, blob);
        }
        let open = self.open.get_or_insert_with(|| OpenEntry {
            base_version,
            operations: Vec::new(),
            pins: Vec::new(),
            pinned_bytes: 0,
            at: now,
            bytes: envelope,
        });
        let update = if RETURN_UPDATE {
            let update = wire::Update {
                revision: Some(wire::Revision {
                    epoch: epoch.clone(),
                    version: self.version,
                }),
                base_version,
                operations: operations.iter().map(|stored| stored.wire(epoch)).collect(),
            };
            for stored in operations {
                open.push(stored, epoch);
            }
            Some(update)
        } else {
            #[expect(
                clippy::iter_with_drain,
                reason = "reuse the bounded scratch allocation for the next publication"
            )]
            for stored in operations.drain(..) {
                open.push(stored, epoch);
            }
            if self.running && operations.capacity() <= 4 {
                self.operations = operations;
            }
            None
        };
        open.pinned_bytes = open
            .pinned_bytes
            .saturating_add(pins.iter().map(|blob| blob.bytes.len()).sum::<usize>());
        open.pins.extend(pins);
        if to_u64(open.cost()) > self.limits.log_bytes {
            // Too large for the log: not retained, as a sealed entry of this
            // size would not be, and the bodies it pinned are released.
            self.clear_log_and_open();
        } else if open.bytes >= SEAL_BYTES {
            self.seal();
        } else {
            self.expire_log(now);
        }
        update
    }

    fn check_cost(&self, old: usize, new: usize) -> Result<(), Error> {
        let cost = self
            .logical_bytes
            .saturating_sub(old)
            .checked_add(new)
            .ok_or(Error::ResourceExhausted)?;
        if to_u64(cost) > self.limits.state_bytes {
            Err(Error::ResourceExhausted)
        } else {
            Ok(())
        }
    }

    fn set_metadata(
        &mut self,
        value: wire::Metadata,
        operations: &mut Vec<Stored>,
    ) -> Result<(), Error> {
        let stateful = stateful(value.kind);
        let key = (
            value.kind,
            if value.kind == 22 {
                String::new()
            } else {
                value.key.clone()
            },
        );
        if stateful {
            // The page's query string is also the browser's address, which
            // the browser changes on its own (back and forward, links): an
            // assignment equal to the last one sent still goes, as in
            // Streamlit, or the address would keep what the browser left.
            // A page's timer is armed again by each full run that sets it,
            // with a config the server already sent: a full run's start
            // drops the timer from the state (`forget_page_timer`), which
            // makes that config differ from the one kept.
            if self.metadata.get(&key) == Some(&value) && value.kind != PAGE_INFO {
                return Ok(());
            }
            let old = self.metadata.get(&key).map_or(0, metadata_cost);
            let new = metadata_cost(&value);
            self.check_cost(old, new)?;
            self.logical_bytes = recount(self.logical_bytes, old, new);
            self.metadata.insert(key, value.clone());
        }
        operations.push(Stored::wire_op(Change::Metadata(value)));
        Ok(())
    }

    #[expect(
        clippy::map_err_ignore,
        reason = "errors are bounded codes that carry no data"
    )]
    fn ingest_metadata(
        &mut self,
        kind: forward_msg::Type,
        active: &str,
        operations: &mut Vec<Stored>,
    ) -> Result<(), Error> {
        let mut key = String::new();
        #[expect(
            clippy::wildcard_enum_match_arm,
            reason = "every other message passes as is; `metadata` names the kinds it takes"
        )]
        let kind = match kind {
            forward_msg::Type::AutoRerun(value) => {
                key.clone_from(&value.fragment_id);
                forward_msg::Type::AutoRerun(value)
            }
            forward_msg::Type::StopAutoRerun(value) => {
                for id in &value.fragment_ids {
                    if let Some(old) = self.metadata.remove(&(21, id.clone())) {
                        self.logical_bytes = recount(self.logical_bytes, metadata_cost(&old), 0);
                    }
                }
                forward_msg::Type::StopAutoRerun(value)
            }
            forward_msg::Type::PageConfigChanged(mut value) => {
                if let Some(old) = self.metadata.get(&(13, String::new())) {
                    let previous = blitnoi_proto::PageConfig::decode(old.data.clone())
                        .map_err(|_| Error::InvalidMessage)?;
                    if value.title.is_empty() {
                        value.title = previous.title;
                    }
                    if value.favicon.is_empty() {
                        value.favicon = previous.favicon;
                    }
                    if value.layout == 2 {
                        value.layout = previous.layout;
                    }
                    if value.initial_sidebar_state == 3 {
                        value.initial_sidebar_state = previous.initial_sidebar_state;
                    }
                    if value.initial_sidebar_width.is_none() {
                        value.initial_sidebar_width = previous.initial_sidebar_width;
                    }
                    if let Some(menu) = value.menu_items.as_mut() {
                        if let Some(old_menu) = previous.menu_items {
                            if menu.get_help_url.is_empty() && !menu.hide_get_help {
                                menu.get_help_url = old_menu.get_help_url;
                                menu.hide_get_help = old_menu.hide_get_help;
                            }
                            if menu.report_a_bug_url.is_empty() && !menu.hide_report_a_bug {
                                menu.report_a_bug_url = old_menu.report_a_bug_url;
                                menu.hide_report_a_bug = old_menu.hide_report_a_bug;
                            }
                            if menu.about_section_md.is_empty() && !menu.clear_about_md {
                                menu.about_section_md = old_menu.about_section_md;
                            }
                        }
                    } else {
                        value.menu_items = previous.menu_items;
                    }
                    // A call that says nothing of the page's timer leaves the
                    // run's own; a full run starts without one (`start`).
                    value.run_every = value.run_every.or(previous.run_every);
                }
                forward_msg::Type::PageConfigChanged(value)
            }
            value => value,
        };
        let mut metadata = metadata(kind, active)?;
        metadata.key = if metadata.kind == 22 {
            self.run
                .as_ref()
                .map_or_else(String::new, |run| run.run_id.clone())
        } else {
            key
        };
        self.set_metadata(metadata, operations)
    }

    /// Drops the page's rerun interval from the config kept: Streamlit
    /// derives it again on every full run, and the browser disarms its timer
    /// at that run's start, so nothing is sent.
    #[expect(
        clippy::map_err_ignore,
        reason = "errors are bounded codes that carry no data"
    )]
    fn forget_page_timer(&mut self) -> Result<(), Error> {
        let Some(kept) = self.metadata.get_mut(&(PAGE_CONFIG, String::new())) else {
            return Ok(());
        };
        let mut config = blitnoi_proto::PageConfig::decode(kept.data.clone())
            .map_err(|_| Error::InvalidMessage)?;
        if config.run_every.take().is_some() {
            let old = metadata_cost(kept);
            kept.data = config.encode_to_vec().into();
            self.logical_bytes = recount(self.logical_bytes, old, metadata_cost(kept));
        }
        Ok(())
    }

    /// A run's start: `identity` is the run the message's metadata names
    /// (`ForwardMsgMetadata.run`, Streamlit 1.67).
    fn start(
        &mut self,
        session: &NewSession,
        identity: blitnoi_proto::RunIdentity,
        active: &str,
        operations: &mut Vec<Stored>,
    ) -> Result<(), Error> {
        let run = wire::RunStarted {
            run_id: identity.script_run_id,
            page: session.page_script_hash.clone(),
            fragments: identity.fragment_ids,
        };
        if run.run_id.is_empty() || run.encoded_len() > 16 * 1024 {
            return Err(Error::InvalidMessage);
        }
        let page_changed = self
            .run
            .as_ref()
            .is_some_and(|previous| previous.page != run.page);
        let main_script_hash = session.main_script_hash.clone();
        let metadata = wire::Metadata {
            kind: 4,
            data: session.encode_to_vec().into(),
            active_script_hash: active.into(),
            key: String::new(),
        };
        let old_run = self.run.as_ref().map_or(0, |r| metadata_cost(&**r));
        let new_run = metadata_cost(&run);
        let old_metadata = self
            .metadata
            .get(&(4, String::new()))
            .map_or(0, metadata_cost);
        self.check_cost(
            old_run.saturating_add(old_metadata),
            new_run.saturating_add(metadata_cost(&metadata)),
        )?;
        self.logical_bytes = recount(self.logical_bytes, old_run, new_run);
        // The combined run + metadata budget was checked before either write.
        self.set_metadata(metadata, operations)?;
        if page_changed {
            self.filter_page(&main_script_hash, operations);
        }
        if run.fragments.is_empty() {
            self.metadata.retain(|(kind, _), value| {
                if *kind == 21 {
                    self.logical_bytes = recount(self.logical_bytes, metadata_cost(value), 0);
                    false
                } else {
                    true
                }
            });
            self.forget_page_timer()?;
        }
        // Transients of unrelated fragments stay; clearing one never clears its
        // anchor. Ancestor fragment ownership is checked during traversal.
        let paths: Vec<_> = self
            .nodes
            .iter()
            .filter(|(path, node)| {
                node.transients.is_some()
                    && !(1..path.len()).filter_map(|i| path.get(..i)).any(|parent| {
                        self.nodes.get(parent).is_some_and(|parent| {
                            !run.fragments.is_empty()
                                && !parent.identity.fragment_id.is_empty()
                                && !run
                                    .fragments
                                    .iter()
                                    .any(|f| **f == *parent.identity.fragment_id)
                        })
                    })
            })
            .map(|(path, _)| path.clone())
            .collect();
        for path in paths {
            let Some(node) = self.nodes.get_mut(&*path) else {
                continue;
            };
            let old = node.cost(&path, &self.epoch);
            node.transients = None;
            self.logical_bytes = recount(self.logical_bytes, old, node.cost(&path, &self.epoch));
            operations.push(Stored::wire_op(Change::Transients(wire::Transients {
                key: node.key,
                path: path.to_vec(),
                run_id: run.run_id.clone(),
                ..Default::default()
            })));
        }
        let empty = self
            .nodes
            .iter()
            .filter(|(_, n)| n.content.is_none() && n.transients.is_none())
            .map(|(p, _)| p.clone())
            .collect();
        self.remove_paths(empty, operations);
        self.compact_paths(operations);
        self.running = true;
        self.run = Some(Arc::new(run.clone()));
        operations.push(Stored::wire_op(Change::RunStarted(run)));
        Ok(())
    }

    fn clear_logo(&mut self, operations: &mut Vec<Stored>) {
        if let Some(old) = self.metadata.remove(&(22, String::new())) {
            self.logical_bytes = recount(self.logical_bytes, metadata_cost(&old), 0);
            operations.push(Stored::wire_op(Change::Metadata(wire::Metadata {
                kind: 22,
                ..Default::default()
            })));
        }
    }

    /// Navigation retains main-script nodes. Anchor and transient ownership are
    /// independent, while removing a block also removes its descendants.
    fn filter_page(&mut self, main: &str, operations: &mut Vec<Stored>) {
        let mut removed = BTreeSet::new();
        let mut anchors_removed = BTreeSet::new();
        let epoch = &self.epoch;
        for (path, node) in &mut self.nodes {
            if ancestor_paths(path)
                .any(|parent| removed.contains(parent) || anchors_removed.contains(parent))
            {
                removed.insert(path.clone());
                continue;
            }
            let old = node.cost(path, epoch);
            let old_payloads = node.payload_cost();
            let before = node.state.clone();
            if &*node.identity.active_script_hash != main {
                if node.block.is_some() {
                    anchors_removed.insert(path.clone());
                }
                unpin_node(&mut self.blobs, &node.state);
                node.clear_content();
                node.block = None;
                node.toast = false;
                node.widget_id = None;
                node.lazy_source_id = None;
                node.form_id = None;
                sync_lazy_source(&mut self.lazy_sources, node);
            }
            self.payload_bytes = recount(self.payload_bytes, old_payloads, node.payload_cost());
            if node
                .transients
                .as_ref()
                .is_some_and(|t| &*t.identity.active_script_hash != main)
            {
                node.transients = None;
            }
            self.logical_bytes = recount(self.logical_bytes, old, node.cost(path, epoch));
            if node.content.is_none() && node.transients.is_none() {
                removed.insert(path.clone());
            } else if !node.same_wire(&before) {
                operations.push(Stored::node(true, path, node));
            } else {
                // The node sends as it did: nothing to replace.
            }
        }
        self.remove_paths(removed.into_iter().collect(), operations);
        self.compact_paths(operations);
        if self
            .metadata
            .get(&(22, String::new()))
            .is_some_and(|logo| logo.active_script_hash != main)
        {
            self.clear_logo(operations);
        }
    }

    #[expect(
        clippy::too_many_lines,
        reason = "the steps of a delta, read in the order they run"
    )]
    fn delta(
        &mut self,
        path: Vec<u32>,
        mut delta: blitnoi_proto::Delta,
        active: &str,
        operations: &mut Vec<Stored>,
        pins: &mut Vec<Arc<Blob>>,
        effects: &mut Vec<(wire::Operation, bool, Option<Arc<Blob>>)>,
    ) -> Result<(), Error> {
        let run = Arc::clone(self.run.as_ref().ok_or(Error::InvalidMessage)?);
        if path.len() < 2
            || path.len() > to_usize(self.limits.max_path_depth)
            || path.first().is_some_and(|section| *section > 3)
            || path
                .iter()
                .skip(1)
                .any(|index| *index >= self.limits.max_nodes)
        {
            return Err(Error::InvalidPath);
        }
        for parent in ancestor_paths(&path) {
            if self
                .nodes
                .get(parent)
                .is_none_or(|node| node.block.is_none())
            {
                return Err(Error::InvalidPath);
            }
        }
        let old = self.nodes.get(path.as_slice());
        if old.is_none() && path.last().is_some_and(|last| *last != 0) {
            let mut previous = path.clone();
            if let Some(last) = previous.last_mut() {
                *last = last.saturating_sub(1);
            }
            if !self.nodes.contains_key(previous.as_slice()) {
                return Err(Error::InvalidPath);
            }
        }
        if old.is_none()
            && (self.nodes.len() >= to_usize(self.limits.max_nodes) || self.next_key == u64::MAX)
        {
            return Err(Error::ResourceExhausted);
        }
        // Compare the serialized element directly with this position's content.
        // Most reruns keep it: avoid hashing, the global interning lock, cloning
        // the node and rebuilding its HTTP references. Reuse the prepared bytes
        // on a miss so changed elements are encoded only once as well.
        let mut prepared = None;
        if let Some(delta::Type::NewElement(element)) = delta.r#type.as_mut() {
            if old.is_some_and(|node| {
                node.widget_id.as_deref() == crate::widgets::element_id(element)
            }) {
                element.blitnoi_focus = None;
            }
            if !element_has_effect(element) {
                let mut fields = take_large_fields(element, to_usize(self.limits.inline_bytes));
                let mut data = element.encode_to_vec();
                if !fields.is_empty() && data.len() > to_usize(self.limits.inline_bytes) {
                    restore_large_fields(element, std::mem::take(&mut fields));
                    data = element.encode_to_vec();
                }
                let unchanged = old.is_some_and(|node| {
                    node.block.is_none()
                        && !node.toast
                        && node.transients.is_none()
                        && node.content.as_ref().is_some_and(|blob| blob.bytes == data)
                        && node.kind == i32::from(wire::content::Kind::Element)
                        && !node.external
                        && fields.len() == node.payloads.len()
                        && fields.iter().zip(&node.payloads).all(
                            |((new_path, bytes), (field_path, blob))| {
                                new_path == field_path && *bytes == blob.bytes
                            },
                        )
                });
                if unchanged {
                    return self.keep_element(
                        &path,
                        &run.run_id,
                        &delta.fragment_id,
                        active,
                        operations,
                    );
                }
                prepared = Some((data, fields));
            }
        }
        let identity = self
            .interner
            .intern(&run.run_id, &delta.fragment_id, active);
        let mut node = old
            .cloned()
            .unwrap_or_else(|| Box::new(StoredNode::new(self.next_key, Arc::clone(&identity))));
        let old_cost = old.map_or(0, |previous| previous.cost(&path, &self.epoch));
        let old_payloads = old.map_or(0, |previous| previous.payload_cost());
        let inserted = old.is_none();
        let mut discard_children = false;
        let mut effect_content = None;
        let change = match delta.r#type.ok_or(Error::InvalidMessage)? {
            delta::Type::NewTransient(transient) => {
                let elements: Bytes = transient.encode_to_vec().into();
                node.transients = Some(Box::new(Transients {
                    elements: elements.clone(),
                    identity: Arc::clone(&identity),
                }));
                Stored::wire_op(Change::Transients(wire::Transients {
                    key: node.key,
                    path: path.clone(),
                    elements,
                    run_id: run.run_id.clone(),
                    fragment_id: delta.fragment_id.clone(),
                    active_script_hash: active.into(),
                }))
            }
            content @ (delta::Type::NewElement(_) | delta::Type::AddBlock(_)) => {
                let (kind, data, effect, block, toast, fields) = match content {
                    delta::Type::NewElement(mut element) => {
                        node.lazy_source_id = lazy_source(&element);
                        node.form_id = crate::widgets::form_id(&element).map(Box::from);
                        let widget_id = crate::widgets::element_id(&element).map(Box::from);
                        // The extension asks for focus on mount, not on every
                        // script rerun that emits the same widget.
                        if !inserted && node.widget_id == widget_id {
                            element.blitnoi_focus = None;
                        }
                        node.widget_id = widget_id;
                        let toast = matches!(element.r#type, Some(element::Type::Toast(_)));
                        let effect = element_has_effect(&element);
                        if effect {
                            let ephemeral = toast
                                || matches!(
                                    element.r#type,
                                    Some(element::Type::Balloons(_) | element::Type::Snow(_))
                                );
                            effect_content = Some((
                                element.encode_to_vec(),
                                ephemeral,
                                wire::content::Kind::Element,
                            ));
                            clear_assignment(&mut element);
                            element.blitnoi_focus = None;
                            element.has_one_shot_effect = Some(false);
                            if ephemeral {
                                element.r#type =
                                    Some(element::Type::Empty(blitnoi_proto::Empty {}));
                            }
                        }
                        // Large Arrow buffers leave the element and travel by
                        // content; the rest stays inline, unless even that
                        // rest is too large for a frame, in which case the
                        // whole element travels apart as before.
                        let (data, fields) = prepared
                            .take()
                            .unwrap_or_else(|| (element.encode_to_vec(), Vec::new()));
                        (
                            wire::content::Kind::Element,
                            data,
                            effect,
                            None,
                            toast,
                            fields,
                        )
                    }
                    delta::Type::AddBlock(mut block) => {
                        node.lazy_source_id = None;
                        node.form_id = None;
                        let effect = block_has_effect(&block);
                        if effect {
                            effect_content =
                                Some((block.encode_to_vec(), false, wire::content::Kind::Block));
                            block.blitnoi_form_clear = None;
                            block.blitnoi_form_focus = None;
                        }
                        node.widget_id = crate::widgets::block_id(&block).map(Box::from);
                        let shape = BlockShape::of(&block);
                        let same = node.block.as_ref() == Some(&shape);
                        discard_children = !same;
                        (
                            wire::content::Kind::Block,
                            block.encode_to_vec(),
                            effect,
                            Some(shape),
                            false,
                            Vec::new(),
                        )
                    }
                    #[expect(clippy::unreachable, reason = "the arm above takes the transients")]
                    delta::Type::NewTransient(_) => unreachable!(),
                };
                let blob = self.store.intern(data.into())?;
                let mut field_blobs = Vec::with_capacity(fields.len());
                for (field_path, bytes) in fields {
                    field_blobs.push((field_path, self.store.intern_large(bytes)?));
                }
                let same_fields = field_blobs.len() == node.payloads.len()
                    && field_blobs
                        .iter()
                        .zip(&node.payloads)
                        .all(|((_, new), (_, current))| Arc::ptr_eq(new, current));
                let unchanged = !effect
                    && same_fields
                    && node
                        .content
                        .as_ref()
                        .is_some_and(|current| Arc::ptr_eq(current, &blob))
                    && node.kind == i32::from(kind);
                discard_children |= kind == wire::content::Kind::Element && node.block.is_some();
                node.identity = Arc::clone(&identity);
                if node
                    .transients
                    .as_ref()
                    .is_none_or(|t| t.identity.run_id != identity.run_id)
                {
                    node.transients = None;
                }
                if !unchanged {
                    node.generation = self.version.saturating_add(1);
                }
                node.external =
                    field_blobs.is_empty() && blob.bytes.len() > to_usize(self.limits.inline_bytes);
                node.kind = i32::from(kind);
                node.content = Some(Arc::clone(&blob));
                node.payloads = field_blobs
                    .iter()
                    .map(|(field_path, field)| (field_path.clone(), Arc::clone(field)))
                    .collect();
                if !unchanged {
                    pins.extend(field_blobs.into_iter().map(|(_, field)| field));
                    pins.push(blob);
                }
                node.block = block;
                node.toast = toast;
                if unchanged {
                    Stored::Kept(Arc::clone(&identity), node.key)
                } else {
                    let replace =
                        !inserted && old.is_some_and(|previous| previous.content.is_some());
                    Stored::node(replace, &path, &node.state)
                }
            }
        };
        let mut ancestors = Vec::new();
        let mut old_ancestors = 0;
        let mut new_ancestors = 0;
        for parent_path in ancestor_paths(&path) {
            #[expect(
                clippy::expect_used,
                reason = "the parents were validated before the page changed"
            )]
            let parent = self.nodes.get(parent_path).expect("validated parent");
            if parent.identity.run_id != identity.run_id {
                let mut changed = parent.clone();
                changed.identity = self.interner.with_run(&parent.identity, &identity.run_id);
                old_ancestors = recount(old_ancestors, 0, parent.cost(parent_path, &self.epoch));
                new_ancestors = recount(new_ancestors, 0, changed.cost(parent_path, &self.epoch));
                ancestors.push((parent_path.to_vec(), changed));
            }
        }
        self.check_cost(
            old_cost.saturating_add(old_ancestors),
            node.cost(&path, &self.epoch).saturating_add(new_ancestors),
        )?;
        if let Some((data, ephemeral, kind)) = effect_content {
            let data = Bytes::from(data);
            let mut event = node.wire(&path, &self.epoch);
            event.content = Some(wire::Content {
                kind: kind.into(),
                hash: blake3::hash(&data).to_hex().to_string(),
                data: data.clone(),
                payloads: vec![],
            });
            let operation = op(Change::Replace(event));
            // A body larger than `inline_bytes` travels apart, as a node's
            // does; whatever is still too large for a frame is the run's
            // failure here, not the connection's when the effect is sent.
            let apart = (data.len() > to_usize(self.limits.inline_bytes))
                .then(|| self.store.intern(data))
                .transpose()?;
            let sent = apart.as_ref().map_or_else(
                || operation.encoded_len(),
                |blob| {
                    let mut sent = operation.clone();
                    send_apart(&mut sent, blob, &self.epoch);
                    sent.encoded_len()
                },
            );
            if sent.saturating_add(EFFECT_ENVELOPE) > to_usize(self.limits.frame_bytes) {
                return Err(Error::ResourceExhausted);
            }
            effects.push((operation, ephemeral, apart));
        }
        if discard_children {
            self.remove_descendants(&path, operations);
        }
        self.logical_bytes = recount(self.logical_bytes, old_cost, node.cost(&path, &self.epoch));
        self.payload_bytes = recount(self.payload_bytes, old_payloads, node.payload_cost());
        if inserted {
            // A key a node: u64::MAX nodes are never reached.
            self.next_key = self.next_key.saturating_add(1);
        }
        if let Some(previous) = self.nodes.get(path.as_slice()) {
            unpin_node(&mut self.blobs, &previous.state);
        }
        pin_node(&mut self.blobs, &node.state);
        sync_lazy_source(&mut self.lazy_sources, &node);
        self.nodes.insert(Path::from(path), node);
        // Setting a child touches ancestor block run identities, as Streamlit's
        // immutable setIn visitor does, including on transient-only changes.
        self.logical_bytes = recount(self.logical_bytes, old_ancestors, new_ancestors);
        for (parent_path, parent) in ancestors {
            self.nodes.insert(Path::from(parent_path), parent);
        }
        operations.push(change);
        Ok(())
    }

    /// Renew an unchanged element and its ancestors in place, only after the
    /// combined metadata growth has passed the same atomic state budget check.
    fn keep_element(
        &mut self,
        path: &[u32],
        run: &str,
        fragment: &str,
        active: &str,
        operations: &mut Vec<Stored>,
    ) -> Result<(), Error> {
        let identity = self.interner.intern(run, fragment, active);
        let node = self.nodes.get(path).ok_or(Error::InvalidPath)?;
        let key = node.key;
        let mut old = node.identity.wire_len();
        let mut new = identity.wire_len();
        // A parent already renewed by this run (by an earlier child) stays.
        let mut stale_parents = Vec::new();
        for parent_path in ancestor_paths(path) {
            let parent = self.nodes.get(parent_path).ok_or(Error::InvalidPath)?;
            if parent.identity.run_id != identity.run_id {
                old = old.saturating_add(string_field_cost(&parent.identity.run_id));
                new = new.saturating_add(string_field_cost(run));
                stale_parents.push(parent_path);
            }
        }
        self.check_cost(old, new)?;
        self.logical_bytes = recount(self.logical_bytes, old, new);
        for parent_path in stale_parents {
            #[expect(
                clippy::expect_used,
                reason = "the parents were read above, and nothing removed them"
            )]
            let parent = self.nodes.get_mut(parent_path).expect("validated parent");
            parent.identity = self.interner.with_run(&parent.identity, run);
        }
        #[expect(
            clippy::expect_used,
            reason = "the element was read above, and nothing removed it"
        )]
        let element = self.nodes.get_mut(path).expect("existing element");
        if element.identity != identity {
            element.identity = Arc::clone(&identity);
        }
        operations.push(Stored::Kept(identity, key));
        Ok(())
    }

    fn remove_descendants(&mut self, parent: &[u32], operations: &mut Vec<Stored>) {
        let paths: Vec<_> = self
            .nodes
            .range::<[u32], _>((
                std::ops::Bound::Included(parent),
                std::ops::Bound::Unbounded,
            ))
            .take_while(|(path, _)| path.starts_with(parent))
            .filter(|(path, _)| path.len() > parent.len())
            .map(|(path, _)| path.clone())
            .collect();
        self.remove_paths(paths, operations);
    }

    fn remove_paths(&mut self, paths: Vec<Path>, operations: &mut Vec<Stored>) {
        let mut keys = Vec::new();
        for path in paths {
            if let Some(node) = self.nodes.remove(&*path) {
                unpin_node(&mut self.blobs, &node.state);
                self.lazy_sources.remove(&node.key);
                self.logical_bytes = recount(self.logical_bytes, node.cost(&path, &self.epoch), 0);
                self.payload_bytes = recount(self.payload_bytes, node.payload_cost(), 0);
                keys.push(node.key);
            }
        }
        if !keys.is_empty() {
            self.paths_dirty = true;
            operations.push(Stored::wire_op(Change::Remove(wire::Remove { keys })));
        }
    }

    /// Forgets the values of widgets the finished run no longer shows, as
    /// the browser does at a run's finish (`removeInactive`). A reloaded page
    /// takes the retained state back before any run: a value kept for a
    /// widget gone from the page would be sent again, and the widget's
    /// callback would run when it is shown again.
    fn forget_removed_widgets(&mut self, operations: &mut Vec<Stored>) {
        if self.widgets.widgets.is_empty() {
            return;
        }
        let shown: BTreeSet<&str> = self
            .nodes
            .values()
            .filter_map(|node| node.widget_id.as_deref())
            .collect();
        if self
            .widgets
            .widgets
            .iter()
            .all(|state| shown.contains(state.id.as_str()))
        {
            return;
        }
        let mut widgets = self.widgets.clone();
        widgets
            .widgets
            .retain(|state| shown.contains(state.id.as_str()));
        // The retained state is measured with its capacity: the copy the
        // update carries must measure the same.
        widgets.widgets.shrink_to_fit();
        self.logical_bytes = recount(
            self.logical_bytes,
            crate::widgets::retained_bytes(&self.widgets),
            crate::widgets::retained_bytes(&widgets),
        );
        self.widgets = widgets.clone();
        // The output was refused before the finish when the revisions ran out.
        self.widgets_version = self.version.saturating_add(1);
        operations.push(Stored::wire_op(Change::Widgets(widgets)));
    }

    fn compact_paths(&mut self, operations: &mut Vec<Stored>) {
        if !self.paths_dirty {
            return;
        }
        let mut parents = BTreeMap::<Path, Path>::new();
        let mut next = BTreeMap::<Path, u32>::new();
        let mut nodes = BTreeMap::new();
        for (path, node) in std::mem::take(&mut self.nodes) {
            let parent = path.split_last().map_or(&[][..], |(_, parent)| parent);
            let mut updated = parents
                .get(parent)
                .cloned()
                .unwrap_or_else(|| Path::from(parent));
            let index = next.entry(Path::from(parent)).or_default();
            updated.push(*index);
            // A sibling's index: a level holds fewer than u32::MAX children.
            *index = index.saturating_add(1);
            parents.insert(path.clone(), updated.clone());
            if path != updated {
                let old = node.cost(&path, &self.epoch);
                self.logical_bytes =
                    recount(self.logical_bytes, old, node.cost(&updated, &self.epoch));
                operations.push(Stored::wire_op(Change::Relocate(wire::Relocate {
                    key: node.key,
                    path: updated.to_vec(),
                })));
            }
            nodes.insert(updated, node);
        }
        self.nodes = nodes;
        self.paths_dirty = false;
    }

    #[expect(
        clippy::too_many_lines,
        reason = "the steps of a run's finish, read in the order they run"
    )]
    #[expect(
        clippy::map_err_ignore,
        reason = "errors are bounded codes that carry no data"
    )]
    fn finish(&mut self, status: i32, operations: &mut Vec<Stored>) -> Result<(), Error> {
        let status = forward_msg::ScriptFinishedStatus::try_from(status)
            .map_err(|_| Error::InvalidMessage)?;
        let run = Arc::clone(self.run.as_ref().ok_or(Error::InvalidMessage)?);
        if matches!(
            status,
            forward_msg::ScriptFinishedStatus::FinishedSuccessfully
                | forward_msg::ScriptFinishedStatus::FinishedFragmentRunSuccessfully
        ) {
            let mut removed = BTreeSet::new();
            let mut anchors_removed = BTreeSet::new();
            let mut changed = Vec::new();
            for (path, node) in &self.nodes {
                let stale = *node.identity.run_id != *run.run_id;
                let ancestor_removed = ancestor_paths(path)
                    .any(|parent| removed.contains(parent) || anchors_removed.contains(parent));
                if ancestor_removed {
                    removed.insert(path.clone());
                    continue;
                }
                let modified_fragment_parent = ancestor_paths(path).any(|parent| {
                    self.nodes.get(parent).is_some_and(|parent| {
                        *parent.identity.run_id == *run.run_id
                            && run
                                .fragments
                                .iter()
                                .any(|f| **f == *parent.identity.fragment_id)
                    })
                });
                let content_stale = if run.fragments.is_empty() {
                    stale && !node.toast
                } else if node.block.is_some() {
                    stale && modified_fragment_parent
                } else {
                    stale
                        && modified_fragment_parent
                        && !node.identity.fragment_id.is_empty()
                        && !node.toast
                };
                let transient_stale = node
                    .transients
                    .as_ref()
                    .is_none_or(|t| *t.identity.run_id != *run.run_id)
                    && (run.fragments.is_empty()
                        || (modified_fragment_parent
                            && node
                                .transients
                                .as_ref()
                                .is_some_and(|t| !t.identity.fragment_id.is_empty())));
                if !content_stale && (!transient_stale || node.transients.is_none()) {
                    if node.content.is_none() && node.transients.is_none() {
                        removed.insert(path.clone());
                    }
                    continue;
                }
                let mut updated = node.clone();
                if content_stale {
                    updated.clear_content();
                    updated.block = None;
                    updated.toast = false;
                    updated.widget_id = None;
                    updated.lazy_source_id = None;
                    updated.form_id = None;
                    updated.generation = self.version.saturating_add(1);
                    anchors_removed.insert(path.clone());
                }
                if transient_stale && let Some(transients) = updated.transients.as_mut() {
                    let mut transient =
                        blitnoi_proto::Transient::decode(transients.elements.clone())
                            .map_err(|_| Error::InvalidMessage)?;
                    transient
                        .elements
                        .retain(|element| matches!(element.r#type, Some(element::Type::Toast(_))));
                    transients.elements = transient.encode_to_vec().into();
                    if transients.elements.is_empty() {
                        updated.transients = None;
                    }
                }
                if updated.content.is_none() && updated.transients.is_none() {
                    removed.insert(path.clone());
                } else if !updated.same_wire(&node.state) {
                    changed.push((path.clone(), updated));
                } else {
                    // The node sends as it did: nothing to replace.
                }
            }
            self.remove_paths(removed.into_iter().collect(), operations);
            for (path, node) in changed {
                #[expect(
                    clippy::expect_used,
                    reason = "a changed node is not among the removed ones"
                )]
                let surviving = self.nodes.get(&*path).expect("surviving node");
                let old = surviving.cost(&path, &self.epoch);
                self.payload_bytes = recount(
                    self.payload_bytes,
                    surviving.payload_cost(),
                    node.payload_cost(),
                );
                self.logical_bytes =
                    recount(self.logical_bytes, old, node.cost(&path, &self.epoch));
                unpin_node(&mut self.blobs, &surviving.state);
                pin_node(&mut self.blobs, &node.state);
                sync_lazy_source(&mut self.lazy_sources, &node);
                operations.push(Stored::node(true, &path, &node.state));
                self.nodes.insert(path, node);
            }
            self.compact_paths(operations);
            self.forget_removed_widgets(operations);
            if run.fragments.is_empty()
                && self
                    .metadata
                    .get(&(22, String::new()))
                    .is_some_and(|logo| logo.key != run.run_id)
            {
                self.clear_logo(operations);
            }
            self.runtime_ready = true;
        }
        self.running = false;
        self.last_status = status.into();
        operations.push(Stored::wire_op(Change::RunFinished(wire::RunFinished {
            status: status.into(),
            run_id: run.run_id.clone(),
        })));
        Ok(())
    }

    pub fn expire_log(&mut self, now: u64) {
        self.effects.expire(now);
        // An entry still open past the log's age is as expired as a sealed
        // one: a parked session keeps no journal.
        if self
            .open
            .as_ref()
            .is_some_and(|open| now.saturating_sub(open.at) > u64::from(self.limits.log_age_ms))
            && let Some(open) = self.open.take()
        {
            for blob in &open.pins {
                unpin_blob(&mut self.blobs, blob);
            }
        }
        while let Some(entry) = self.log.front()
            && (to_u64(self.log_bytes) > self.limits.log_bytes
                || now.saturating_sub(entry.at) > u64::from(self.limits.log_age_ms))
        {
            self.pop_log();
        }
        self.shrink_log();
    }

    /// Drops the journal's entries that the browser has applied, through
    /// `revision`: a resumption replays from the browser's applied revision,
    /// never behind one it acknowledged (S-22), so no resumption needs them.
    /// They held the earlier versions of the page's content, retained until
    /// the log's age otherwise.
    pub fn release_log_through(&mut self, revision: &wire::Revision) {
        if revision.epoch != self.epoch {
            return;
        }
        while let Some(entry) = self.log.front()
            && entry.version <= revision.version
        {
            self.pop_log();
        }
        self.shrink_log();
    }

    fn pop_log(&mut self) {
        if let Some(removed) = self.log.pop_front() {
            self.log_bytes = recount(self.log_bytes, removed.bytes, 0);
            for blob in &removed.pins {
                unpin_blob(&mut self.blobs, blob);
            }
        }
    }

    fn shrink_log(&mut self) {
        // Parked sessions must release the journal's backing allocation too.
        // VecDeque::pop_front/clear alone retain its largest-ever capacity.
        if self.log.is_empty() {
            self.log = VecDeque::new();
        } else if self.log.capacity() >= 64
            && self
                .log
                .capacity()
                .checked_div(4)
                .is_some_and(|quarter| self.log.len() < quarter)
        {
            self.log.shrink_to(self.log.len().saturating_mul(2));
        } else {
            // Only below a quarter of its capacity does the journal shrink.
        }
    }

    /// None means the bounded log does not cover the gap. A caller compares the
    /// encoded replay cost with a snapshot before selecting the transport path.
    #[must_use]
    pub fn replay(&mut self, revision: &wire::Revision) -> Option<Vec<wire::Update>> {
        self.seal();
        if revision.epoch != self.epoch || revision.version > self.version {
            return None;
        }
        if revision.version == self.version {
            return Some(vec![]);
        }
        let index = self.log_index(revision.version)?;
        Some(
            self.log
                .iter()
                .skip(index)
                .map(|entry| entry.update(&self.epoch))
                .collect(),
        )
    }

    /// The encoded bytes a replay from `revision` would send, or None when the
    /// log does not cover the gap. A caller takes the snapshot path when this
    /// exceeds the state's own size (S-22).
    #[must_use]
    pub fn replay_cost(&mut self, revision: &wire::Revision) -> Option<usize> {
        self.seal();
        if revision.epoch != self.epoch || revision.version > self.version {
            return None;
        }
        if revision.version == self.version {
            return Some(0);
        }
        let index = self.log_index(revision.version)?;
        Some(if index == 0 {
            self.log_bytes
        } else {
            self.log
                .back()?
                .cumulative_bytes
                .wrapping_sub(self.log.get(index.checked_sub(1)?)?.cumulative_bytes)
        })
    }

    // Entries are consecutive: each starts where the previous one ended. An
    // oversized entry clears the entire log, and eviction only removes its
    // prefix, so no interior gaps can exist.
    fn log_index(&self, version: u64) -> Option<usize> {
        self.log
            .binary_search_by_key(&version, |entry| entry.base_version)
            .ok()
    }

    /// Only references owned by this session authorize a content lookup. The
    /// global deduplication index is deliberately not exposed as a hash oracle.
    #[must_use]
    pub fn payload(&self, hash: &str) -> Option<Arc<Blob>> {
        let (weak, count) = self.blobs.get(hash)?;
        (*count > 0).then(|| weak.upgrade()).flatten()
    }

    /// A dataset registration is usable only at its current page position and
    /// content generation. Replay logs alone do not authorize new computation.
    #[must_use]
    pub fn has_lazy_source(&self, key: u64, generation: u64, source: &str) -> bool {
        self.lazy_sources
            .get(&key)
            .is_some_and(|(node_gen, src)| *node_gen == generation && src.as_ref() == source)
    }

    /// Pack adjacent keeps without resending an unchanged element payload. The
    /// caller supplies the connection's sent revision, not its lagging ACK.
    #[must_use]
    pub fn compose(&mut self, base: &wire::Revision) -> Option<wire::Update> {
        self.compose_until(base, self.version)
    }

    /// Preserve essential-effect barriers while coalescing state updates.
    #[must_use]
    pub fn compose_until(&mut self, base: &wire::Revision, through: u64) -> Option<wire::Update> {
        self.compose_bounded(base, through, usize::MAX, usize::MAX, false)
    }

    /// Bound live replay work before cloning payloads. A single revision is
    /// atomic and may exceed the byte budget; the transport then stages a
    /// snapshot. A batch holds at most one run's start, and a finish ends it
    /// (only the metadata that follows the finish, the idle status, still
    /// travels with it), so completion callbacks observe their own tree even
    /// when several runs have accumulated, and a quick run is one frame from
    /// its start to its idle status, rendered once.
    #[must_use]
    pub fn compose_batch(
        &mut self,
        base: &wire::Revision,
        through: u64,
        max_updates: usize,
        max_bytes: usize,
    ) -> Option<wire::Update> {
        self.compose_bounded(base, through, max_updates, max_bytes, true)
    }

    fn compose_bounded(
        &mut self,
        base: &wire::Revision,
        through: u64,
        max_updates: usize,
        max_bytes: usize,
        run_barriers: bool,
    ) -> Option<wire::Update> {
        if base.epoch != self.epoch || max_updates == 0 {
            return None;
        }
        self.seal();
        let index = self.log_index(base.version)?;
        let mut revision = base.clone();
        let mut operations: Vec<wire::Operation> = Vec::new();
        let mut bytes = 0_usize;
        let mut ended = false;
        for entry in self.log.iter().skip(index) {
            if entry.version > through {
                break;
            }
            // Entries are atomic: the first one goes whole, however many
            // revisions it spans; later ones must fit the revision budget.
            if revision.version != base.version
                && entry.version.saturating_sub(base.version) > to_u64(max_updates)
            {
                break;
            }
            let size = entry.wire_bytes;
            if revision.version != base.version
                && ((run_barriers && (entry.starts() || (ended && !entry.trailing())))
                    || size > max_bytes.saturating_sub(bytes))
            {
                break;
            }
            bytes = bytes.saturating_add(size);
            revision.version = entry.version;
            for stored in &entry.operations {
                let operation = stored.wire(&self.epoch);
                if let Some(Change::Keep(next)) = operation.change.as_ref()
                    && let Some(wire::Operation {
                        change: Some(Change::Keep(previous)),
                    }) = operations.last_mut()
                    && same_keep(previous, next)
                {
                    previous.keys.extend_from_slice(&next.keys);
                    previous.ranges.extend_from_slice(&next.ranges);
                } else {
                    operations.push(operation);
                }
            }
            ended |= entry.ends();
        }
        for operation in &mut operations {
            if let Some(Change::Keep(keep)) = operation.change.as_mut() {
                pack_keep(&mut keep.keys, &mut keep.ranges);
            }
        }
        if revision.version == base.version {
            return None;
        }
        Some(wire::Update {
            revision: Some(revision),
            base_version: base.version,
            operations,
        })
    }

    /// Rendering-only state, safe to package in an offline export. Execution
    /// outcomes and event journals belong to a live session, never an export.
    #[must_use]
    pub fn export(&self) -> SnapshotLease {
        let mut lease = self.snapshot();
        lease.snapshot.effects.clear();
        lease.snapshot.outcomes.clear();
        lease.snapshot.running = false;
        lease.snapshot.runtime_ready = false;
        lease
    }

    #[must_use]
    pub fn snapshot(&self) -> SnapshotLease {
        let mut nodes = Vec::with_capacity(self.nodes.len());
        let mut pins = Vec::new();
        for (path, node) in &self.nodes {
            let wire = node.wire(path, &self.epoch);
            if let Some(blob) = &node.content {
                pins.push(Arc::clone(blob));
            }
            pins.extend(node.payloads.iter().map(|(_, blob)| Arc::clone(blob)));
            nodes.push(wire);
        }
        // Defaults stay in element content during live updates. Materialize
        // missing widget values only for snapshots, avoiding a growing full
        // widget-state operation for every widget emitted during a run.
        let mut widgets = self.widgets.clone();
        let assigned: BTreeSet<_> = widgets
            .widgets
            .iter()
            .map(|widget| widget.id.clone())
            .collect();
        for node in self.nodes.values().filter(|node| {
            node.block.is_none()
                && node
                    .widget_id
                    .as_ref()
                    .is_some_and(|id| !assigned.contains(&**id))
        }) {
            if let Some(value) = node
                .content
                .as_ref()
                .and_then(|blob| Element::decode(blob.bytes.clone()).ok())
                .as_ref()
                .and_then(crate::widgets::initial)
            {
                widgets.widgets.push(value);
            }
        }
        SnapshotLease {
            snapshot: wire::Snapshot {
                protocol_version: 1,
                revision: Some(self.revision()),
                nodes,
                metadata: self.metadata.values().cloned().collect(),
                run: self.run.as_deref().cloned(),
                running: self.running,
                last_status: self.last_status,
                widgets: Some(widgets),
                outcomes: vec![],
                effects: self.effects.unhandled(),
                runtime_ready: self.runtime_ready,
            },
            pins,
        }
    }
}

/// The paths of the blocks holding `path`, outermost first.
fn ancestor_paths(path: &[u32]) -> impl Iterator<Item = &[u32]> {
    (2..path.len()).filter_map(|depth| path.get(..depth))
}

fn pin_blob(blobs: &mut HashMap<String, (Weak<Blob>, usize)>, blob: &Arc<Blob>) {
    if let Some((weak, count)) = blobs.get_mut(&blob.hash) {
        *weak = Arc::downgrade(blob);
        *count = count.saturating_add(1);
    } else {
        blobs.insert(blob.hash.clone(), (Arc::downgrade(blob), 1));
    }
}

fn unpin_blob(blobs: &mut HashMap<String, (Weak<Blob>, usize)>, blob: &Arc<Blob>) {
    if let Some((_, count)) = blobs.get_mut(&blob.hash) {
        *count = count.saturating_sub(1);
        if *count == 0 {
            blobs.remove(&blob.hash);
        }
    }
}

fn pin_node(blobs: &mut HashMap<String, (Weak<Blob>, usize)>, node: &NodeState) {
    if let Some(blob) = &node.content {
        pin_blob(blobs, blob);
    }
    for (_, blob) in &node.payloads {
        pin_blob(blobs, blob);
    }
}

fn unpin_node(blobs: &mut HashMap<String, (Weak<Blob>, usize)>, node: &NodeState) {
    if let Some(blob) = &node.content {
        unpin_blob(blobs, blob);
    }
    for (_, blob) in &node.payloads {
        unpin_blob(blobs, blob);
    }
}

fn sync_lazy_source(lazy_sources: &mut HashMap<u64, (u64, Box<str>)>, node: &StoredNode) {
    if let Some(source) = &node.lazy_source_id {
        lazy_sources.insert(node.key, (node.generation, source.clone()));
    } else {
        lazy_sources.remove(&node.key);
    }
}

fn lazy_source(element: &Element) -> Option<Box<str>> {
    let Some(element::Type::Dataframe(frame)) = &element.r#type else {
        return None;
    };
    frame
        .lazy_data
        .as_ref()
        .map(|source| source.source_id.as_str().into())
}

const fn op(change: Change) -> wire::Operation {
    wire::Operation {
        change: Some(change),
    }
}

/// `ForwardMsg.page_info_changed`, the page's query string.
const PAGE_INFO: u32 = 12;
/// The kind of the page's config, `st.set_page_config`'s.
const PAGE_CONFIG: u32 = 13;

const fn stateful(kind: u32) -> bool {
    matches!(kind, 4 | 9 | 12 | 13 | 14 | 21 | 22 | 23 | 1002)
}

/// Whether `message` carries an observable effect (S-15): a toast, a value
/// assignment, focus, a one-shot flag or an ephemeral message.
#[must_use]
pub fn message_has_effect(message: &ForwardMsg) -> bool {
    message.blitnoi_client_storage.is_some() || message.r#type.as_ref().is_some_and(is_effect)
}

fn is_effect(kind: &forward_msg::Type) -> bool {
    match kind {
        forward_msg::Type::Delta(value) => match value.r#type.as_ref() {
            Some(delta::Type::NewElement(element)) => element_has_effect(element),
            Some(delta::Type::AddBlock(block)) => block_has_effect(block),
            _ => false,
        },
        forward_msg::Type::NewSession(_)
        | forward_msg::Type::ScriptFinished(_)
        | forward_msg::Type::RefHash(_)
        | forward_msg::Type::HeartbeatAck(_)
        | forward_msg::Type::PageInfoChanged(_)
        | forward_msg::Type::PageConfigChanged(_)
        | forward_msg::Type::GitInfoChanged(_)
        | forward_msg::Type::SessionStatusChanged(_)
        | forward_msg::Type::Navigation(_)
        | forward_msg::Type::AutoRerun(_)
        | forward_msg::Type::Logo(_) => false,
        forward_msg::Type::PageProfile(_)
        | forward_msg::Type::SessionEvent(_)
        | forward_msg::Type::PageNotFound(_)
        | forward_msg::Type::FileUrlsResponse(_)
        | forward_msg::Type::StopAutoRerun(_)
        | forward_msg::Type::AuthRedirect(_)
        | forward_msg::Type::ParentMessage(_)
        | forward_msg::Type::BackendOperationResponse(_) => true,
    }
}

fn metadata(kind: forward_msg::Type, active: &str) -> Result<wire::Metadata, Error> {
    macro_rules! encode {
        ($number:expr,$value:expr) => {
            ($number, $value.encode_to_vec())
        };
    }
    let (kind, data) = match kind {
        forward_msg::Type::PageInfoChanged(value) => encode!(12, value),
        forward_msg::Type::PageConfigChanged(value) => encode!(13, value),
        forward_msg::Type::GitInfoChanged(value) => encode!(14, value),
        forward_msg::Type::PageProfile(value) => encode!(18, value),
        forward_msg::Type::SessionStatusChanged(value) => encode!(9, value),
        forward_msg::Type::SessionEvent(value) => encode!(10, value),
        forward_msg::Type::Navigation(value) => encode!(23, value),
        forward_msg::Type::PageNotFound(value) => encode!(15, value),
        forward_msg::Type::FileUrlsResponse(value) => encode!(19, value),
        forward_msg::Type::AutoRerun(value) => encode!(21, value),
        forward_msg::Type::StopAutoRerun(value) => encode!(28, value),
        forward_msg::Type::Logo(value) => encode!(22, value),
        forward_msg::Type::AuthRedirect(value) => encode!(24, value),
        forward_msg::Type::ParentMessage(value) => encode!(20, value),
        forward_msg::Type::BackendOperationResponse(value) => encode!(27, value),
        forward_msg::Type::NewSession(_)
        | forward_msg::Type::Delta(_)
        | forward_msg::Type::ScriptFinished(_)
        | forward_msg::Type::RefHash(_)
        | forward_msg::Type::HeartbeatAck(_) => return Err(Error::InvalidMessage),
    };
    Ok(wire::Metadata {
        kind,
        data: data.into(),
        active_script_hash: active.into(),
        key: String::new(),
    })
}

fn block_has_effect(block: &Block) -> bool {
    block.blitnoi_form_clear.is_some_and(|counter| counter != 0)
        || block.blitnoi_form_focus.is_some_and(|counter| counter != 0)
}

fn element_has_effect(element: &Element) -> bool {
    if element.blitnoi_focus == Some(true) {
        return true;
    }
    if element.has_one_shot_effect == Some(true) {
        return true;
    }
    macro_rules! assigned { ($($variant:ident),* $(,)?) => { match element.r#type.as_ref() {
        $(Some(element::Type::$variant(value)) => value.set_value,)*
        Some(element::Type::Toast(_) | element::Type::Balloons(_) | element::Type::Snow(_)) => true,
        _ => false,
    } }; }
    assigned!(
        TextInput,
        TextArea,
        NumberInput,
        Slider,
        Checkbox,
        ColorPicker,
        DateInput,
        TimeInput,
        DateTimeInput,
        Selectbox,
        Multiselect,
        Radio,
        ButtonGroup,
        ChatInput,
        Pagination,
        Feedback
    )
}

const fn clear_assignment(element: &mut Element) {
    // Only these payloads currently expose set_value. Keep the match exhaustive
    // in tests against the vendored descriptor when adding upstream widgets.
    macro_rules! clear { ($($variant:ident),* $(,)?) => { match element.r#type.as_mut() {
        $(Some(element::Type::$variant(value)) => value.set_value = false,)*
        _ => {},
    } }; }
    clear!(
        TextInput,
        TextArea,
        NumberInput,
        Slider,
        Checkbox,
        ColorPicker,
        DateInput,
        TimeInput,
        DateTimeInput,
        Selectbox,
        Multiselect,
        Radio,
        ButtonGroup,
        ChatInput,
        Pagination,
        Feedback
    );
}

#[cfg(test)]
fn wire_of(tree: &ReplicatedSession, path: &[u32]) -> wire::Node {
    tree.nodes[path].wire(path, &tree.epoch)
}

#[cfg(test)]
mod tests {
    use super::*;
    use blitnoi_proto::{Delta, ForwardMsgMetadata, Markdown, Transient, block};

    #[test]
    fn lazy_sources_follow_generation_and_survive_durable_page_restore() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        let frame = Element {
            r#type: Some(element::Type::Dataframe(blitnoi_proto::Dataframe {
                lazy_data: Some(blitnoi_proto::LazyDataframe {
                    source_id: "dataset-v1".into(),
                    ..Default::default()
                }),
                ..Default::default()
            })),
            ..Default::default()
        };
        tree.ingest(
            delta(&[0, 0], "", delta::Type::NewElement(frame.clone())),
            0,
        )
        .unwrap();
        let node = tree.snapshot().snapshot.nodes[0].clone();
        assert!(tree.has_lazy_source(node.key, node.generation, "dataset-v1"));
        assert!(!tree.has_lazy_source(node.key, node.generation + 1, "dataset-v1"));
        assert!(!tree.has_lazy_source(node.key, node.generation, "other"));
        let lease = tree.snapshot();
        let restored = ReplicatedSession::restore(
            lease.snapshot.clone(),
            tree.effect_checkpoint(),
            crate::default_limits(),
            Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
            |hash| lease.payload(hash).map(|blob| blob.bytes.clone()),
        )
        .unwrap();
        assert!(restored.has_lazy_source(node.key, node.generation, "dataset-v1"));
        assert!(!restored.runtime_ready());
        tree.ingest(delta(&[0, 0], "", delta::Type::NewElement(frame)), 0)
            .unwrap();
        assert!(tree.has_lazy_source(node.key, node.generation, "dataset-v1"));
        put(&mut tree, &[0, 0], "", "gone");
        assert!(!tree.has_lazy_source(node.key, node.generation, "dataset-v1"));
    }

    #[test]
    fn a_finished_run_forgets_the_values_of_widgets_it_no_longer_shows() {
        fn input(id: &str) -> Element {
            Element {
                r#type: Some(element::Type::TextInput(blitnoi_proto::TextInput {
                    id: id.into(),
                    ..Default::default()
                })),
                ..Default::default()
            }
        }
        fn ids(tree: &ReplicatedSession) -> Vec<&str> {
            let mut ids: Vec<_> = tree
                .widget_states()
                .widgets
                .iter()
                .map(|state| state.id.as_str())
                .collect();
            ids.sort_unstable();
            ids
        }
        let mut tree = session();
        start(&mut tree, "first", &[]);
        for (index, id) in [(0, "kept"), (1, "gone")] {
            tree.ingest(
                delta(&[0, index], "", delta::Type::NewElement(input(id))),
                0,
            )
            .unwrap();
        }
        finish(&mut tree);
        let typed = |id: &str| WidgetState {
            id: id.into(),
            value: Some(blitnoi_proto::widget_state::Value::StringValue(
                "typed".into(),
            )),
        };
        tree.set_widgets(
            WidgetStates {
                widgets: vec![typed("kept"), typed("gone")],
            },
            0,
        )
        .unwrap();
        // A run that shows both keeps both.
        start(&mut tree, "second", &[]);
        for (index, id) in [(0, "kept"), (1, "gone")] {
            tree.ingest(
                delta(&[0, index], "", delta::Type::NewElement(input(id))),
                0,
            )
            .unwrap();
        }
        let before = tree.revision();
        finish(&mut tree);
        assert_eq!(ids(&tree), ["gone", "kept"]);
        assert!(tree.patched_widgets(Some(&before), vec![], &[]).is_some());
        // The next run shows only one: the other's value goes, in a revision
        // the browser hears of, which a patch on an older base cannot use.
        start(&mut tree, "third", &[]);
        tree.ingest(
            delta(&[0, 0], "", delta::Type::NewElement(input("kept"))),
            0,
        )
        .unwrap();
        let base = tree.revision();
        finish(&mut tree);
        assert_eq!(ids(&tree), ["kept"]);
        assert!(tree.patched_widgets(Some(&base), vec![], &[]).is_none());
        assert!(
            tree.patched_widgets(Some(&tree.revision()), vec![], &[])
                .is_some()
        );
        // A reloaded page restores the retained state from the snapshot.
        let restored = tree.snapshot().snapshot.widgets.unwrap();
        assert_eq!(restored.widgets.len(), 1);
        assert_eq!(restored.widgets[0].id, "kept");
    }

    fn assigned_text(value: &str) -> Element {
        Element {
            r#type: Some(element::Type::TextArea(blitnoi_proto::TextArea {
                id: "verbatim".into(),
                value: Some(value.into()),
                set_value: true,
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    #[test]
    fn large_effect_bodies_travel_apart_and_the_journal_keeps_them_whole() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        let text = "Segment de transcription. ".repeat(6000);
        tree.ingest(
            delta(&[0, 0], "", delta::Type::NewElement(assigned_text(&text))),
            0,
        )
        .unwrap();
        let effects = tree.effects(0).unwrap();
        let Some(Change::Replace(sent)) = &effects[0].operation.as_ref().unwrap().change else {
            panic!("element effect");
        };
        let content = sent.content.as_ref().unwrap();
        assert!(content.data.is_empty(), "the body is not inline");
        let [reference] = content.payloads.as_slice() else {
            panic!("one reference");
        };
        assert_eq!(reference.field_path, Vec::<u32>::new());
        assert_eq!(reference.hash, content.hash);
        assert_eq!(
            reference.url,
            format!("_blitnoi/blob/epoch/{}", content.hash)
        );
        let body = tree.payload(&content.hash).unwrap().bytes.clone();
        let Some(element::Type::TextArea(area)) = Element::decode(body.clone()).unwrap().r#type
        else {
            panic!("text area");
        };
        assert!(area.set_value);
        assert_eq!(area.value.as_deref(), Some(text.as_str()));
        let frame = wire::ServerFrame {
            connection_generation: u64::MAX,
            message: Some(wire::server_frame::Message::Effect(effects[0].clone())),
        };
        assert!(frame.encoded_len() < to_usize(crate::default_limits().frame_bytes));
        // The journal, and so a checkpoint, keeps the body inline; a restore
        // serves it by reference again.
        let journal = tree.effect_checkpoint();
        let Some(Change::Replace(kept)) = &journal.records[0]
            .effect
            .as_ref()
            .unwrap()
            .operation
            .as_ref()
            .unwrap()
            .change
        else {
            panic!("journaled effect");
        };
        assert_eq!(kept.content.as_ref().unwrap().data, body);
        let lease = tree.snapshot();
        let mut snapshot = lease.snapshot.clone();
        snapshot.effects.clear();
        let restored = ReplicatedSession::restore(
            snapshot,
            journal,
            crate::default_limits(),
            Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
            |hash| lease.payload(hash).map(|blob| blob.bytes.clone()),
        )
        .unwrap();
        assert_eq!(restored.effects(0).unwrap(), effects);
        assert!(restored.payload(&content.hash).is_some());
        // Handling the effect releases its body.
        tree.acknowledge_effects(effects[0].seq).unwrap();
        assert!(tree.payload(&content.hash).is_none());
    }

    #[test]
    fn an_effect_too_large_for_a_frame_fails_the_run_and_leaves_the_page() {
        let limits = wire::Limits {
            inline_bytes: 64 * 1024,
            ..crate::default_limits()
        };
        let mut tree = ReplicatedSession::new(
            "epoch".into(),
            limits,
            Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
        )
        .unwrap();
        start(&mut tree, "first", &[]);
        put(&mut tree, &[0, 0], "", "before");
        let revision = tree.revision();
        let text = "x".repeat(64 * 1024 - 300);
        assert_eq!(
            tree.ingest(
                delta(&[0, 0], "", delta::Type::NewElement(assigned_text(&text))),
                0,
            ),
            Err(Error::ResourceExhausted)
        );
        assert_eq!(tree.revision(), revision);
        assert_eq!(
            tree.effects(0).unwrap(),
            Vec::<blitnoi_proto::blitnoi::session::v1::Effect>::new()
        );
        // Below the frame, the same effect travels inline.
        let half = "x".repeat(32 * 1024);
        tree.ingest(
            delta(&[0, 0], "", delta::Type::NewElement(assigned_text(&half))),
            0,
        )
        .unwrap();
        let effects = tree.effects(0).unwrap();
        let Some(Change::Replace(sent)) = &effects[0].operation.as_ref().unwrap().change else {
            panic!("element effect");
        };
        assert_eq!(
            sent.content.as_ref().unwrap().payloads,
            Vec::<blitnoi_proto::blitnoi::session::v1::PayloadReference>::new()
        );
    }

    #[test]
    fn focus_and_form_clearing_are_journaled_but_not_replayed_by_snapshots() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        let input = Element {
            blitnoi_focus: Some(true),
            r#type: Some(element::Type::TextInput(blitnoi_proto::TextInput {
                id: "name".into(),
                ..Default::default()
            })),
            ..Default::default()
        };
        tree.ingest(
            delta(&[0, 0], "", delta::Type::NewElement(input.clone())),
            0,
        )
        .unwrap();
        let states = WidgetStates {
            widgets: vec![WidgetState {
                id: "name".into(),
                ..Default::default()
            }],
        };
        assert!(tree.contains_widgets(&states));
        assert_eq!(tree.effects(0).unwrap().len(), 1);
        let content = tree.snapshot().snapshot.nodes[0].content.clone().unwrap();
        assert_ne!(
            Element::decode(content.data).unwrap().blitnoi_focus,
            Some(true)
        );
        tree.ingest(delta(&[0, 0], "", delta::Type::NewElement(input)), 0)
            .unwrap();
        assert_eq!(
            tree.effects(0).unwrap().len(),
            1,
            "a rerun must not refocus a retained widget"
        );
        let form = Block {
            blitnoi_form_clear: Some(9),
            blitnoi_form_focus: Some(10),
            r#type: Some(block::Type::Form(block::Form {
                form_id: "form".into(),
                ..Default::default()
            })),
            ..Default::default()
        };
        tree.ingest(delta(&[0, 1], "", delta::Type::AddBlock(form)), 0)
            .unwrap();
        let form_content = tree.snapshot().snapshot.nodes[1].content.clone().unwrap();
        let block = Block::decode(form_content.data).unwrap();
        assert_eq!(block.blitnoi_form_clear, None);
        assert_eq!(block.blitnoi_form_focus, None);
        let effects = tree.effects(0).unwrap();
        assert_eq!(effects.len(), 2);
        let Some(Change::Replace(effect)) = &effects[1].operation.as_ref().unwrap().change else {
            panic!("block effect");
        };
        let effect_content = effect.content.as_ref().unwrap();
        assert_eq!(effect_content.kind, i32::from(wire::content::Kind::Block));
        assert_eq!(
            Block::decode(effect_content.data.clone())
                .unwrap()
                .blitnoi_form_clear,
            Some(9)
        );
        put(&mut tree, &[0, 0], "", "widget removed");
        assert!(!tree.contains_widgets(&states));
    }

    #[test]
    fn durable_restore_checks_blobs_paths_and_requires_runtime_rebuilding() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        put(&mut tree, &[0, 0], "", &"large".repeat(5000));
        tree.ingest(
            ForwardMsg {
                r#type: Some(forward_msg::Type::ScriptFinished(0)),
                ..Default::default()
            },
            1,
        )
        .unwrap();
        let mut lease = tree.snapshot();
        lease.snapshot.effects.clear();
        let restore = |snapshot| {
            ReplicatedSession::restore(
                snapshot,
                tree.effect_checkpoint(),
                crate::default_limits(),
                Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
                |hash| lease.payload(hash).map(|blob| blob.bytes.clone()),
            )
        };
        let restored = restore(lease.snapshot.clone()).unwrap();
        assert_eq!(restored.revision(), tree.revision());
        assert!(!restored.runtime_ready());
        assert_eq!(restored.snapshot().snapshot.nodes, lease.snapshot.nodes);
        assert_eq!(restored.log_bytes(), 0);
        let mut broken = lease.snapshot.clone();
        broken.nodes[0].path = vec![0, 1];
        restore(broken).unwrap_err();
        ReplicatedSession::restore(
            lease.snapshot.clone(),
            tree.effect_checkpoint(),
            crate::default_limits(),
            Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
            |_| None,
        )
        .unwrap_err();
    }

    fn session() -> ReplicatedSession {
        ReplicatedSession::new(
            "epoch".into(),
            crate::default_limits(),
            Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
        )
        .unwrap()
    }
    fn start(tree: &mut ReplicatedSession, run: &str, fragments: &[&str]) {
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: run.into(),
                        fragment_ids: fragments.iter().map(|s| (*s).into()).collect(),
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                ..Default::default()
            },
            0,
        )
        .unwrap();
    }
    fn element(text: &str) -> Element {
        Element {
            r#type: Some(element::Type::Markdown(Markdown {
                body: text.into(),
                ..Default::default()
            })),
            ..Default::default()
        }
    }
    fn delta(path: &[u32], fragment: &str, value: delta::Type) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: path.to_vec(),
                active_script_hash: "main".into(),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                fragment_id: fragment.into(),
                r#type: Some(value),
            })),
            ..Default::default()
        }
    }
    fn put(tree: &mut ReplicatedSession, path: &[u32], fragment: &str, text: &str) -> wire::Update {
        tree.ingest(
            delta(path, fragment, delta::Type::NewElement(element(text))),
            0,
        )
        .unwrap()
        .unwrap()
    }
    fn block(tree: &mut ReplicatedSession, path: &[u32], fragment: &str) {
        tree.ingest(
            delta(
                path,
                fragment,
                delta::Type::AddBlock(Block {
                    r#type: Some(block::Type::Vertical(block::Vertical::default())),
                    ..Default::default()
                }),
            ),
            0,
        )
        .unwrap();
    }
    fn finish(tree: &mut ReplicatedSession) {
        tree.ingest(
            ForwardMsg {
                r#type: Some(forward_msg::Type::ScriptFinished(
                    forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
                )),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        assert_accounting(tree);
    }
    fn assert_accounting(tree: &ReplicatedSession) {
        if let Some(open) = &tree.open {
            assert_eq!(
                open.pinned_bytes,
                open.pins.iter().map(|blob| blob.bytes.len()).sum::<usize>()
            );
        }
        let cost: usize = [
            tree.nodes
                .iter()
                .map(|(path, node)| node.cost(path, &tree.epoch))
                .sum::<usize>(),
            tree.metadata.values().map(metadata_cost).sum::<usize>(),
            tree.run.as_ref().map_or(0, |r| metadata_cost(&**r)),
            crate::widgets::retained_bytes(&tree.widgets),
        ]
        .into_iter()
        .sum();
        assert_eq!(tree.logical_bytes, cost);
    }

    /// Every sealed entry measures as the update it composes to, and the
    /// open entry's estimate never falls short of it.
    fn assert_journal_lengths(tree: &ReplicatedSession) {
        let epoch = tree.epoch.clone();
        if let Some(open) = &tree.open {
            let actual: usize = [
                envelope_len(&epoch, tree.version, open.base_version),
                open.operations
                    .iter()
                    .map(|stored| delimited_len(stored.wire(&epoch).encoded_len()))
                    .sum::<usize>(),
            ]
            .into_iter()
            .sum();
            assert!(open.bytes >= actual, "{} < {actual}", open.bytes);
            for stored in &open.operations {
                assert_eq!(stored.wire_len(&epoch), stored.wire(&epoch).encoded_len());
            }
        }
        for entry in &tree.log {
            assert_eq!(entry.wire_bytes, entry.update(&epoch).encoded_len());
        }
    }

    #[test]
    fn stored_nodes_measure_as_their_wire_form() {
        let mut interner = Interner::default();
        let store = ContentStore::new(1024 * 1024, 100);
        let blob = |text: &str| store.intern(Bytes::from(text.to_owned())).unwrap();
        let identities = [
            interner.intern("", "", ""),
            interner.intern("r", "", "a".repeat(64).as_str()),
            interner.intern("run-128".repeat(20).as_str(), "fragment", "hash"),
        ];
        let mut nodes = Vec::new();
        for identity in &identities {
            for key in [0, 1, 127, 128, u64::MAX] {
                for generation in [0, 1, 300] {
                    for (content, external, payloads) in [
                        (None, false, 0),
                        (Some(blob("")), false, 0),
                        (Some(blob("inline")), false, 0),
                        (Some(blob("inline with fields")), false, 1),
                        (Some(blob("inline with fields")), false, 3),
                        (Some(blob("apart")), true, 0),
                    ] {
                        for kind in [0, 1] {
                            for transients in [None, Some(""), Some("t")] {
                                nodes.push(NodeState {
                                    key,
                                    generation,
                                    identity: Arc::clone(identity),
                                    content: content.clone(),
                                    kind,
                                    external,
                                    payloads: (0..payloads)
                                        .map(|index| {
                                            (
                                                vec![40, 1, u32::try_from(index).unwrap(), 2, 1],
                                                blob(&"x".repeat(200 * (index + 1))),
                                            )
                                        })
                                        .collect(),
                                    transients: transients.map(|elements| {
                                        Box::new(Transients {
                                            elements: Bytes::from(elements.to_owned()),
                                            identity: Arc::clone(&identities[1]),
                                        })
                                    }),
                                });
                            }
                        }
                    }
                }
            }
        }
        let paths: [&[u32]; 4] = [&[], &[0, 0], &[1, 300, 2], &[0, 1, 2, 3, 4, 5, 6]];
        for (index, node) in nodes.iter().enumerate() {
            for path in paths {
                for epoch in ["", "e", "epoch-of-some-length"] {
                    assert_eq!(
                        node.wire_len(path, epoch),
                        node.wire(path, epoch).encoded_len(),
                        "node {index} at {path:?} in {epoch:?}"
                    );
                    for replace in [false, true] {
                        let stored = Stored::node(replace, path, node);
                        assert_eq!(stored.wire_len(epoch), stored.wire(epoch).encoded_len());
                    }
                }
            }
        }
        let mut run = KeepRun {
            identity: Arc::clone(&identities[2]),
            keys: vec![1, 5, 300, u64::MAX],
            ranges: vec![
                wire::KeyRange { first: 0, last: 0 },
                wire::KeyRange {
                    first: 7,
                    last: 200,
                },
            ],
        };
        for identity in &identities {
            run.identity = Arc::clone(identity);
            let stored = Stored::Keep(Box::new(KeepRun {
                identity: Arc::clone(identity),
                keys: run.keys.clone(),
                ranges: run.ranges.clone(),
            }));
            assert_eq!(stored.wire_len(""), stored.wire("").encoded_len());
            for key in [0, 1, u64::MAX] {
                let kept = Stored::Kept(Arc::clone(identity), key);
                assert_eq!(kept.wire_len(""), kept.wire("").encoded_len());
            }
        }
        let wire = Stored::wire_op(Change::Remove(wire::Remove { keys: vec![1, 2] }));
        assert_eq!(wire.wire_len(""), wire.wire("").encoded_len());
    }

    #[test]
    fn journal_entries_measure_as_the_updates_they_compose() {
        let mut tree = session();
        for run in 0..3 {
            let id = format!("run-{run}");
            start(&mut tree, &id, if run == 2 { &["f"] } else { &[] });
            assert_journal_lengths(&tree);
            block(&mut tree, &[0, 0], "");
            for index in 0..40 {
                let text = if run == 1 && index % 7 == 0 {
                    format!("changed {index}")
                } else {
                    format!("text {index}")
                };
                put(
                    &mut tree,
                    &[0, 0, index],
                    if index > 30 { "f" } else { "" },
                    &text,
                );
                assert_journal_lengths(&tree);
            }
            tree.ingest_live(
                delta(
                    &[0, 1],
                    "",
                    delta::Type::NewTransient(Transient {
                        elements: vec![element("toast")],
                    }),
                ),
                0,
            )
            .unwrap();
            assert_journal_lengths(&tree);
            finish(&mut tree);
            assert_journal_lengths(&tree);
            tree.seal();
            assert_journal_lengths(&tree);
        }
        // A replay is the sealed entries; a batch composes them.
        let base = wire::Revision {
            epoch: "epoch".into(),
            version: 0,
        };
        let replay = tree.replay(&base).unwrap();
        assert!(replay.len() > 3);
        let composed = tree.compose(&base).unwrap();
        assert_eq!(composed.revision, Some(tree.revision()));
        assert!(
            composed
                .operations
                .iter()
                .filter(|operation| matches!(operation.change, Some(Change::Insert(_))))
                .count()
                >= 41
        );
    }

    #[test]
    fn live_ingest_preserves_snapshots_effects_and_replay() {
        let mut direct = session();
        let mut live = session();
        let base = direct.revision();
        for run in 0..3 {
            let mut messages = vec![ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: format!("run-{run}"),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                ..Default::default()
            }];
            for index in 0..(100 - run) {
                messages.push(delta(
                    &[0, index],
                    "",
                    delta::Type::NewElement(element(if index == run { "changed" } else { "same" })),
                ));
            }
            messages.push(ForwardMsg {
                blitnoi_client_storage: Some("{}".into()),
                ..Default::default()
            });
            messages.push(ForwardMsg {
                r#type: Some(forward_msg::Type::ScriptFinished(
                    forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
                )),
                ..Default::default()
            });
            for message in messages {
                direct.ingest(message.clone(), 0).unwrap();
                live.ingest_live(message, 0).unwrap();
                assert_eq!(direct.snapshot().snapshot, live.snapshot().snapshot);
                assert_eq!(direct.log_bytes(), live.log_bytes());
                assert_eq!(direct.visible_version(), live.visible_version());
                assert_accounting(&live);
                if !live.running {
                    assert_eq!(live.operations.capacity(), 0);
                }
            }
        }
        assert_eq!(direct.effects(0), live.effects(0));
        assert_eq!(direct.replay(&base), live.replay(&base));
        let invalid = delta(&[0, 900], "", delta::Type::NewElement(element("bad")));
        let snapshot = live.snapshot().snapshot;
        assert_eq!(
            direct.ingest(invalid.clone(), 0).unwrap_err(),
            live.ingest_live(invalid, 0).unwrap_err()
        );
        assert_eq!(snapshot, live.snapshot().snapshot);
    }

    fn keep_run() -> KeepRun {
        KeepRun {
            identity: Interner::default().intern("run", "", ""),
            keys: Vec::new(),
            ranges: Vec::new(),
        }
    }

    #[test]
    fn ascending_keeps_retain_a_range_while_the_entry_is_open() {
        let mut previous = keep_run();
        for key in 1..=10_000 {
            extend_keep(&mut previous, &[key], &[]);
        }
        assert_eq!(previous.keys, Vec::<u64>::new());
        assert_eq!(
            previous.ranges,
            vec![wire::KeyRange {
                first: 1,
                last: 10_000
            }]
        );
        // Irregular order, duplicates and the integer boundary remain legal.
        for key in [5, 3, 2, 1, u64::MAX, 0] {
            extend_keep(&mut previous, &[key], &[]);
        }
        pack_keep(&mut previous.keys, &mut previous.ranges);
        assert!(previous.keys.contains(&u64::MAX));
        assert_eq!(
            previous.ranges[0],
            wire::KeyRange {
                first: 0,
                last: 10_000
            }
        );
    }

    #[test]
    fn revisiting_kept_nodes_deduplicates_ranges_and_single_keys() {
        let mut keep = keep_run();
        for key in (1..=12).chain(5..=16).chain([3, 17, 18, 30, u64::MAX]) {
            extend_keep(&mut keep, &[key], &[]);
        }
        pack_keep(&mut keep.keys, &mut keep.ranges);
        assert_eq!(keep.ranges, vec![wire::KeyRange { first: 1, last: 18 }]);
        assert_eq!(keep.keys, vec![30, u64::MAX]);
        let once = keep.wire();
        pack_keep(&mut keep.keys, &mut keep.ranges);
        assert_eq!(keep.wire(), once);
    }

    #[test]
    fn keeping_a_nested_element_checks_all_metadata_growth_before_mutation() {
        let mut tree = session();
        start(&mut tree, "r", &[]);
        block(&mut tree, &[0, 0], "");
        put(&mut tree, &[0, 0, 0], "", "same");
        finish(&mut tree);
        // Cross the protobuf string-length varint boundary as well as renew
        // an ancestor that the script did not explicitly emit this time.
        start(&mut tree, &"r".repeat(128), &[]);
        let before = tree.snapshot().snapshot;
        let bytes = tree.logical_bytes();
        let limit = tree.limits.state_bytes;
        tree.limits.state_bytes = to_u64(bytes);
        let mut message = delta(
            &[0, 0, 0],
            "fragment",
            delta::Type::NewElement(element("same")),
        );
        message.metadata.as_mut().unwrap().active_script_hash = "script".repeat(30);
        assert_eq!(
            tree.ingest(message.clone(), 0),
            Err(Error::ResourceExhausted)
        );
        assert_eq!(tree.snapshot().snapshot, before);
        assert_eq!(tree.logical_bytes(), bytes);
        tree.limits.state_bytes = limit;
        let update = tree.ingest(message, 0).unwrap().unwrap();
        assert!(matches!(update.operations[0].change, Some(Change::Keep(_))));
        assert_accounting(&tree);
        finish(&mut tree);
        assert_eq!(tree.node_count(), 2);
        assert_eq!(wire_of(&tree, &[0, 0]).run_id, "r".repeat(128));
        let node = wire_of(&tree, &[0, 0, 0]);
        assert_eq!(node.fragment_id, "fragment");
        assert_eq!(node.active_script_hash, "script".repeat(30));
    }

    #[test]
    fn page_navigation_preserves_main_nodes_and_clears_stale_logos() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        put(&mut tree, &[0, 0], "", "shared");
        let mut page = delta(&[0, 1], "", delta::Type::NewElement(element("old page")));
        page.metadata.as_mut().unwrap().active_script_hash = "old-page".into();
        tree.ingest(page, 0).unwrap();
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    active_script_hash: "main".into(),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::Logo(blitnoi_proto::Logo {
                    image: "logo.png".into(),
                    ..Default::default()
                })),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        finish(&mut tree);
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: "new-page-run".into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession {
                    page_script_hash: "new-page".into(),
                    main_script_hash: "main".into(),
                    ..Default::default()
                })),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        assert_eq!(tree.node_count(), 1);
        assert!(tree.metadata.contains_key(&(22, String::new())));
        put(&mut tree, &[0, 0], "", "shared");
        finish(&mut tree);
        assert!(!tree.metadata.contains_key(&(22, String::new())));
        assert_accounting(&tree);
    }

    #[test]
    fn composition_stops_at_the_effect_target_revision() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        let before = tree.revision();
        let assigned = Element {
            r#type: Some(element::Type::TextInput(blitnoi_proto::TextInput {
                id: "name".into(),
                value: Some("Alice".into()),
                set_value: true,
                ..Default::default()
            })),
            ..Default::default()
        };
        tree.ingest(delta(&[0, 0], "", delta::Type::NewElement(assigned)), 0)
            .unwrap();
        let barrier = tree.effects(0).unwrap()[0].after_version;
        put(&mut tree, &[0, 0], "", "later page state");
        let update = tree.compose_until(&before, barrier).unwrap();
        assert_eq!(update.revision.unwrap().version, barrier);
        assert!(barrier < tree.revision().version);
        assert!(
            update
                .operations
                .iter()
                .any(|operation| matches!(operation.change, Some(Change::Insert(_))))
        );
        let batch = tree.compose_batch(&before, barrier, 64, 65_472).unwrap();
        assert_eq!(batch.revision.unwrap().version, barrier);
    }

    #[test]
    fn live_batches_bound_replay_and_preserve_run_boundaries() {
        let mut tree = session();
        let before = tree.revision();
        start(&mut tree, "first", &[]);
        let started = tree.revision();
        for index in 0..130 {
            put(&mut tree, &[0, index], "", "unchanged");
        }
        finish(&mut tree);
        let finished = tree.revision();
        start(&mut tree, "second", &[]);
        for index in 0..130 {
            put(&mut tree, &[0, index], "", "unchanged");
        }
        finish(&mut tree);
        let through = tree.revision().version;
        // A run's start opens a batch that its elements join, up to the
        // revision budget: an entry goes whole, so the first run's elements,
        // one entry up to its finish, travel together.
        let first = tree.compose_batch(&before, through, 64, 65_472).unwrap();
        assert_eq!(first.revision.as_ref(), Some(&started));
        let batch = tree.compose_batch(&started, through, 64, 65_472).unwrap();
        assert_eq!(batch.revision.as_ref(), Some(&finished));
        let mut cursor = started;
        let mut boundaries = Vec::new();
        let mut kept = 0;
        while let Some(next_batch) = tree.compose_batch(&cursor, through, 64, 65_472) {
            let next = next_batch.revision.unwrap();
            let mut starts = 0;
            for operation in next_batch.operations {
                match operation.change {
                    Some(Change::RunStarted(_)) => starts += 1,
                    Some(Change::RunFinished(_)) => boundaries.push(next.clone()),
                    Some(Change::Keep(keep)) => {
                        assert_eq!(keep.run_id, "second");
                        assert!(keep.keys.len() <= 3);
                        kept += to_u64(keep.keys.len())
                            + keep
                                .ranges
                                .iter()
                                .map(|range| range.last - range.first + 1)
                                .sum::<u64>();
                    }
                    _ => {}
                }
            }
            assert!(starts <= 1, "a batch holds at most one run's start");
            cursor = next;
        }
        // The first run's finish ends its batch; the second run's start and
        // its 130 keeps, one entry, end at its finish.
        assert_eq!(boundaries, vec![finished, tree.revision()]);
        assert_eq!(kept, 130);
        assert_eq!(cursor.version, through);
    }

    #[test]
    fn live_batches_limit_bytes_without_splitting_an_atomic_revision() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        let before = tree.revision();
        let first = put(&mut tree, &[0, 0], "", "first");
        // Each element its own journal entry, the atomic unit of a batch.
        tree.seal();
        put(&mut tree, &[0, 1], "", "second");
        let through = tree.revision().version;
        for budget in [0, first.encoded_len()] {
            let batch = tree.compose_batch(&before, through, 64, budget).unwrap();
            assert_eq!(batch, first);
        }
        assert!(tree.compose_batch(&before, through, 0, 65_472).is_none());
        assert!(
            tree.compose_batch(
                &wire::Revision {
                    epoch: "other".into(),
                    ..before
                },
                through,
                64,
                65_472
            )
            .is_none()
        );
    }

    #[test]
    fn identical_reruns_keep_content_and_remove_only_stale_nodes() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        put(&mut tree, &[0, 0], "", "same");
        put(&mut tree, &[0, 1], "", "removed");
        finish(&mut tree);
        let original = wire_of(&tree, &[0, 0]);
        start(&mut tree, "second", &[]);
        let update = put(&mut tree, &[0, 0], "", "same");
        assert!(matches!(update.operations[0].change, Some(Change::Keep(_))));
        assert_eq!(wire_of(&tree, &[0, 0]).generation, original.generation);
        finish(&mut tree);
        assert_eq!(tree.node_count(), 1);
        assert_eq!(wire_of(&tree, &[0, 0]).key, original.key);
    }

    #[test]
    fn a_query_string_equal_to_the_last_one_is_sent_again() {
        // The browser changes its address on its own (back and forward): the
        // script's assignment must reach it even when the server sent the
        // same one before. Other page metadata is sent only when it changes.
        let page_info = |query: &str| ForwardMsg {
            r#type: Some(forward_msg::Type::PageInfoChanged(
                blitnoi_proto::PageInfo {
                    query_string: query.into(),
                },
            )),
            ..Default::default()
        };
        let status = || ForwardMsg {
            r#type: Some(forward_msg::Type::SessionStatusChanged(
                blitnoi_proto::SessionStatus::default(),
            )),
            ..Default::default()
        };
        let metadata = |update: Option<wire::Update>| {
            update.is_some_and(|update| {
                update
                    .operations
                    .iter()
                    .any(|op| matches!(op.change, Some(Change::Metadata(_))))
            })
        };
        let mut tree = session();
        start(&mut tree, "first", &[]);
        assert!(metadata(tree.ingest(page_info("value=2"), 0).unwrap()));
        assert!(metadata(tree.ingest(status(), 0).unwrap()));
        finish(&mut tree);
        start(&mut tree, "second", &[]);
        assert!(metadata(tree.ingest(page_info("value=2"), 0).unwrap()));
        assert!(!metadata(tree.ingest(status(), 0).unwrap()));
    }

    fn page_config(title: &str, run_every: Option<f64>) -> ForwardMsg {
        ForwardMsg {
            r#type: Some(forward_msg::Type::PageConfigChanged(
                blitnoi_proto::PageConfig {
                    title: title.into(),
                    run_every,
                    ..Default::default()
                },
            )),
            ..Default::default()
        }
    }

    /// The timers of the page configs an update carries.
    fn page_timers(update: Option<wire::Update>) -> Vec<Option<f64>> {
        update.map_or_else(Vec::new, |update| {
            update
                .operations
                .iter()
                .filter_map(|op| match &op.change {
                    Some(Change::Metadata(value)) if value.kind == PAGE_CONFIG => Some(
                        blitnoi_proto::PageConfig::decode(value.data.clone())
                            .unwrap()
                            .run_every,
                    ),
                    _ => None,
                })
                .collect()
        })
    }

    fn kept_page_timer(tree: &ReplicatedSession) -> Option<f64> {
        let kept = &tree.metadata[&(PAGE_CONFIG, String::new())];
        blitnoi_proto::PageConfig::decode(kept.data.clone())
            .unwrap()
            .run_every
    }

    #[test]
    fn each_full_run_sends_the_page_timer_it_sets() {
        // The browser disarms the page's timer at a full run's start: the
        // same config must reach it on every such run, or the page would
        // rerun once and stop.
        let mut tree = session();
        for run in ["first", "second", "third"] {
            start(&mut tree, run, &[]);
            let sent = tree.ingest(page_config("Live", Some(5.0)), 0).unwrap();
            assert_eq!(page_timers(sent), [Some(5.0)], "{run}");
            finish(&mut tree);
        }
        // A fragment's run keeps the timer, and a later call its value.
        start(&mut tree, "fourth", &["fragment"]);
        assert_eq!(kept_page_timer(&tree), Some(5.0));
        let sent = tree.ingest(page_config("Other", None), 0).unwrap();
        assert_eq!(page_timers(sent), [Some(5.0)]);
        finish(&mut tree);
        // A full run that sets none has none: neither its snapshot nor a
        // later call brings the old one back.
        start(&mut tree, "fifth", &[]);
        assert_eq!(kept_page_timer(&tree), None);
        let again = tree.ingest(page_config("Last", None), 0).unwrap();
        assert_eq!(page_timers(again), [None]);
    }

    #[test]
    fn a_page_timer_turned_off_stays_off_for_the_run() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        tree.ingest(page_config("Live", Some(5.0)), 0).unwrap();
        let sent = tree.ingest(page_config("", Some(0.0)), 0).unwrap();
        assert_eq!(page_timers(sent), [Some(0.0)]);
        let renamed = tree.ingest(page_config("Renamed", None), 0).unwrap();
        assert_eq!(page_timers(renamed), [Some(0.0)]);
    }

    #[test]
    fn fragment_cleanup_preserves_unrelated_content_and_compacts_paths() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        block(&mut tree, &[0, 0], "fragment");
        put(&mut tree, &[0, 0, 0], "fragment", "stale");
        put(&mut tree, &[0, 0, 1], "", "outside fragment");
        put(&mut tree, &[0, 1], "other", "unrelated");
        finish(&mut tree);
        let keep = wire_of(&tree, &[0, 0, 1]).key;
        start(&mut tree, "fragment-run-with-a-longer-id", &["fragment"]);
        block(&mut tree, &[0, 0], "fragment");
        finish(&mut tree);
        assert_eq!(wire_of(&tree, &[0, 0, 0]).key, keep);
        assert!(tree.nodes.contains_key(&[0, 1][..]));
        assert_eq!(tree.node_count(), 3);
    }

    #[test]
    fn transient_run_does_not_renew_the_old_anchor() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        put(&mut tree, &[0, 0], "", "old anchor");
        finish(&mut tree);
        start(&mut tree, "second", &[]);
        tree.ingest(
            delta(
                &[0, 0],
                "",
                delta::Type::NewTransient(Transient {
                    elements: vec![element("spinner")],
                }),
            ),
            0,
        )
        .unwrap();
        finish(&mut tree);
        assert!(wire_of(&tree, &[0, 0]).content.is_none());
        assert!(!wire_of(&tree, &[0, 0]).transients.is_empty());
        start(&mut tree, "third", &[]);
        assert_eq!(tree.node_count(), 0);
        assert_accounting(&tree);
    }

    #[test]
    fn transient_changes_touch_ancestors_and_new_anchor_preserves_current_spinner() {
        let mut tree = session();
        start(&mut tree, "first", &[]);
        block(&mut tree, &[0, 0], "");
        put(&mut tree, &[0, 0, 0], "", "anchor");
        start(&mut tree, "second-longer-run", &[]);
        tree.ingest(
            delta(
                &[0, 0, 0],
                "",
                delta::Type::NewTransient(Transient {
                    elements: vec![element("spinner")],
                }),
            ),
            0,
        )
        .unwrap();
        put(&mut tree, &[0, 0, 0], "", "new anchor");
        finish(&mut tree);
        assert_eq!(tree.node_count(), 2);
        assert!(!wire_of(&tree, &[0, 0, 0]).transients.is_empty());
        assert_eq!(wire_of(&tree, &[0, 0]).run_id, "second-longer-run");
    }

    #[test]
    fn failed_combined_extension_and_delta_budget_is_atomic() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        put(&mut tree, &[0, 0], "", "original");
        let before = tree.snapshot().snapshot;
        tree.limits.state_bytes = to_u64(tree.logical_bytes) + 300;
        let mut message = delta(&[0, 1], "", delta::Type::NewElement(element("new")));
        message.blitnoi_texts = Some("x".repeat(150));
        assert_eq!(tree.ingest(message, 0), Err(Error::ResourceExhausted));
        assert_eq!(tree.snapshot().snapshot, before);
        assert_accounting(&tree);
    }

    #[test]
    fn paths_are_dense_and_a_block_type_change_discards_descendants() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        assert_eq!(
            tree.ingest(
                delta(&[0, 2], "", delta::Type::NewElement(element("gap"))),
                0
            ),
            Err(Error::InvalidPath)
        );
        block(&mut tree, &[0, 0], "");
        put(&mut tree, &[0, 0, 0], "", "child");
        put(&mut tree, &[0, 0], "", "replacement");
        assert_eq!(tree.node_count(), 1);
        assert_accounting(&tree);
    }

    #[test]
    fn repeated_assignments_are_not_keeps_and_snapshots_do_not_repeat_them() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        let element = Element {
            has_one_shot_effect: Some(true),
            r#type: Some(element::Type::TextInput(blitnoi_proto::TextInput {
                id: "assigned-widget".into(),
                set_value: true,
                value: Some("assigned".into()),
                ..Default::default()
            })),
            ..Default::default()
        };
        for _ in 0..2 {
            let update = tree
                .ingest(
                    delta(&[0, 0], "", delta::Type::NewElement(element.clone())),
                    0,
                )
                .unwrap()
                .unwrap();
            assert!(!matches!(
                update.operations[0].change,
                Some(Change::Keep(_))
            ));
        }
        let snapshot = tree.snapshot();
        let clean = Element::decode(
            snapshot.snapshot.nodes[0]
                .content
                .as_ref()
                .unwrap()
                .data
                .clone(),
        )
        .unwrap();
        assert_eq!(clean.has_one_shot_effect, Some(false));
        let Some(element::Type::TextInput(widget)) = clean.r#type else {
            panic!("text input");
        };
        assert!(!widget.set_value);
        let states = snapshot.snapshot.widgets.unwrap();
        assert_eq!(states.widgets[0].id, "assigned-widget");
        assert_eq!(
            states.widgets[0].value,
            Some(blitnoi_proto::widget_state::Value::StringValue(
                "assigned".into()
            ))
        );
    }

    #[test]
    fn expired_log_requires_snapshot_but_pinned_content_stays_alive() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        let revision = tree.revision();
        put(&mut tree, &[0, 0], "", "one");
        tree.seal();
        let snapshot = tree.snapshot();
        put(&mut tree, &[0, 0], "", "two");
        assert_eq!(tree.replay(&revision).unwrap().len(), 2);
        tree.expire_log(60_000);
        assert!(tree.replay(&revision).is_none());
        let with_lease = tree.store.resident_bytes();
        drop(snapshot);
        assert!(tree.store.resident_bytes() < with_lease);
    }

    #[test]
    fn an_acknowledged_revision_releases_the_log_and_its_content() {
        let mut tree = session();
        start(&mut tree, "run", &[]);
        let before = tree.revision();
        put(&mut tree, &[0, 0], "", &"one".repeat(10_000));
        tree.seal();
        let applied = tree.revision();
        put(&mut tree, &[0, 0], "", &"two".repeat(10_000));
        tree.seal();
        let resident = tree.store.resident_bytes();
        tree.release_log_through(&applied);
        // A browser resumes from what it applied: that is still covered,
        // what it acknowledged before is not.
        assert_eq!(tree.replay(&applied).unwrap().len(), 1);
        assert!(tree.replay(&before).is_none());
        assert!(
            tree.store.resident_bytes() < resident,
            "the replaced content went with its entry"
        );
        // Another epoch's revision releases nothing.
        let current = tree.revision();
        tree.release_log_through(&wire::Revision {
            epoch: "another".into(),
            version: current.version,
        });
        assert_eq!(tree.replay(&applied).unwrap().len(), 1);
        tree.release_log_through(&current);
        assert_eq!(tree.replay(&current).unwrap().len(), 0);
        assert!(tree.replay(&applied).is_none());
    }
}

#[cfg(test)]
mod replay_cost_tests {
    use super::*;
    use blitnoi_proto::{Delta, ForwardMsgMetadata, Markdown};

    #[test]
    fn replay_cost_sums_the_covered_log_and_is_none_beyond_it() {
        let store = Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000));
        let mut limits = crate::default_limits();
        limits.log_bytes = 4096;
        let mut tree = ReplicatedSession::new("epoch".into(), limits, store).unwrap();
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: "run".into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        let start = tree.revision();
        assert_eq!(tree.replay_cost(&start), Some(0));
        let mut costs = vec![];
        for index in 0..20_u32 {
            tree.ingest(
                ForwardMsg {
                    metadata: Some(ForwardMsgMetadata {
                        delta_path: vec![0, index],
                        active_script_hash: "main".into(),
                        ..Default::default()
                    }),
                    r#type: Some(forward_msg::Type::Delta(Delta {
                        r#type: Some(delta::Type::NewElement(Element {
                            r#type: Some(element::Type::Markdown(Markdown {
                                body: "x".repeat(200),
                                ..Default::default()
                            })),
                            ..Default::default()
                        })),
                        ..Default::default()
                    })),
                    ..Default::default()
                },
                0,
            )
            .unwrap();
            costs.push(tree.replay_cost(&start));
        }
        // The cost grows with the gap while the log covers it, then the log
        // forgets the oldest entries and the gap needs a snapshot.
        assert!(costs[0].unwrap() > 0);
        assert!(costs[1].unwrap() > costs[0].unwrap());
        assert_eq!(costs.last().copied(), Some(None));
        // Check every remaining base against a direct sum, including an
        // evicted prefix and a prefix counter crossing usize::MAX.
        tree.seal();
        let offset = usize::MAX - tree.log.front().unwrap().cumulative_bytes;
        for entry in &mut tree.log {
            entry.cumulative_bytes = entry.cumulative_bytes.wrapping_add(offset);
        }
        let entries: Vec<_> = tree
            .log
            .iter()
            .map(|entry| {
                (
                    entry.base_version,
                    entry.bytes,
                    Some(wire::Revision {
                        epoch: tree.epoch.clone(),
                        version: entry.version,
                    }),
                )
            })
            .collect();
        for (index, (base_version, _, revision)) in entries.iter().enumerate() {
            let base = wire::Revision {
                epoch: "epoch".into(),
                version: *base_version,
            };
            assert_eq!(
                tree.replay_cost(&base),
                Some(entries.iter().skip(index).map(|e| e.1).sum())
            );
            assert_eq!(tree.replay(&base).unwrap().len(), entries.len() - index);
            assert_eq!(
                tree.compose_batch(&base, tree.version, 1, usize::MAX)
                    .unwrap()
                    .revision,
                *revision
            );
        }
        assert_eq!(tree.replay_cost(&tree.revision()), Some(0));
        assert_eq!(
            tree.replay_cost(&wire::Revision {
                epoch: "other".into(),
                version: 1
            }),
            None
        );
    }
}

#[cfg(test)]
mod field_payload_tests {
    use super::*;
    use blitnoi_proto::{ArrowData, Dataframe, Delta, ForwardMsgMetadata};

    fn frame(data: Bytes) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: vec![0, 0],
                active_script_hash: "main".into(),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(Element {
                    r#type: Some(element::Type::Dataframe(Dataframe {
                        arrow_data: Some(ArrowData { data, styler: None }),
                        columns: "cfg".into(),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn start(tree: &mut ReplicatedSession, run: &str) {
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: run.into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                ..Default::default()
            },
            0,
        )
        .unwrap();
    }

    #[test]
    fn unchanged_large_tables_replay_without_pinning_their_bodies_again() {
        let store = Arc::new(ContentStore::new(64 * 1024 * 1024, 1000));
        let mut tree =
            ReplicatedSession::new("epoch".into(), crate::default_limits(), Arc::clone(&store))
                .unwrap();
        start(&mut tree, "run");
        tree.ingest(frame(Bytes::from(vec![7; 8 * 1024 * 1024])), 0)
            .unwrap();
        let base = tree.revision();
        // Initial insertion exceeds the replay budget and needs a snapshot.
        assert_eq!(tree.log_bytes(), 0);
        let lease = tree.snapshot();
        start(&mut tree, "next");
        for _ in 0..10 {
            tree.ingest(frame(Bytes::from(vec![7; 8 * 1024 * 1024])), 0)
                .unwrap();
        }
        // Two entries: the run's start, then its ten keeps as one.
        assert_eq!(tree.replay(&base).unwrap().len(), 2);
        assert!(tree.log_bytes() < 4096);
        assert!(tree.log.iter().all(|entry| entry.pins.is_empty()));
        tree.ingest(frame(Bytes::from(vec![8; 8 * 1024 * 1024])), 0)
            .unwrap();
        assert!(store.resident_bytes() > 16 * 1024 * 1024);
        drop(lease);
        assert!(store.resident_bytes() < 9 * 1024 * 1024);
        tree.expire_log(60_000);
        assert_eq!(tree.log.capacity(), 0);
    }

    #[test]
    fn large_arrow_buffers_travel_apart_and_equal_buffers_keep_the_node() {
        let store = Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000));
        let limits = crate::default_limits();
        let mut tree = ReplicatedSession::new("epoch".into(), limits, Arc::clone(&store)).unwrap();
        start(&mut tree, "run");
        let data = Bytes::from(vec![7_u8; 100 * 1024]);
        let hash = blake3::hash(&data).to_hex().to_string();
        let update = tree.ingest(frame(data.clone()), 0).unwrap().unwrap();
        let Some(Change::Insert(node)) = &update.operations[0].change else {
            panic!("insert");
        };
        let content = node.content.clone().unwrap();
        assert!(
            !content.data.is_empty(),
            "the rest of the element is inline"
        );
        assert_eq!(content.payloads.len(), 1);
        assert_eq!(content.payloads[0].field_path, vec![40, 1, 1]);
        assert_eq!(content.payloads[0].size, to_u64(data.len()));
        assert_eq!(content.payloads[0].hash, hash);
        assert_eq!(
            content.payloads[0].url,
            format!("_blitnoi/blob/epoch/{hash}")
        );
        let stripped = Element::decode(content.data.clone()).unwrap();
        let Some(element::Type::Dataframe(frame_proto)) = stripped.r#type else {
            panic!("dataframe");
        };
        assert!(frame_proto.arrow_data.unwrap().data.is_empty());
        assert_eq!(frame_proto.columns, "cfg");
        assert!(
            tree.payload(&hash).is_some(),
            "the buffer is served by content"
        );
        assert_eq!(store.resident_bytes(), data.len() + content.data.len());
        // The same bytes in another allocation: recognized, kept, counted once.
        start(&mut tree, "run2");
        let again = Bytes::from(vec![7_u8; 100 * 1024]);
        let kept = tree.ingest(frame(again), 0).unwrap().unwrap();
        assert!(matches!(kept.operations[0].change, Some(Change::Keep(_))));
        assert_eq!(store.resident_bytes(), data.len() + content.data.len());
        // A changed buffer replaces the node and its payload reference.
        start(&mut tree, "run3");
        let other = Bytes::from(vec![8_u8; 100 * 1024]);
        let replaced = tree.ingest(frame(other.clone()), 0).unwrap().unwrap();
        let Some(Change::Replace(replacement)) = &replaced.operations[0].change else {
            panic!("replace");
        };
        assert_eq!(
            replacement.content.as_ref().unwrap().payloads[0].hash,
            blake3::hash(&other).to_hex().as_str()
        );
        // Snapshots pin the buffer; a checkpoint carries it and a restore serves it.
        let lease = tree.snapshot();
        assert!(lease.payload(&blake3::hash(&other).to_hex()).is_some());
        let commands = crate::Commands::new(&limits);
        let bytes = crate::checkpoint(&tree, &commands, "build", "scope", 1, 64 << 20).unwrap();
        let restored =
            crate::restore_checkpoint(bytes, "build", "scope", 2, limits, Arc::clone(&store), 0)
                .unwrap();
        assert!(
            restored
                .tree
                .payload(&blake3::hash(&other).to_hex())
                .is_some()
        );
        assert_eq!(restored.tree.node_count(), 1);
        assert_eq!(restored.tree.logical_bytes(), tree.logical_bytes());
    }

    #[test]
    fn small_buffers_stay_inline_and_oversized_remainders_travel_whole() {
        let store = Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000));
        let mut limits = crate::default_limits();
        limits.inline_bytes = 1024;
        let mut tree = ReplicatedSession::new("epoch".into(), limits, store).unwrap();
        start(&mut tree, "run");
        let update = tree
            .ingest(frame(Bytes::from(vec![1_u8; 100])), 0)
            .unwrap()
            .unwrap();
        let Some(Change::Insert(node)) = &update.operations[0].change else {
            panic!("insert");
        };
        assert_eq!(
            node.content.as_ref().unwrap().payloads,
            Vec::<blitnoi_proto::blitnoi::session::v1::PayloadReference>::new()
        );
        // The remainder itself exceeds a frame: the element travels whole.
        let mut message = frame(Bytes::from(vec![2_u8; 4096]));
        if let Some(forward_msg::Type::Delta(Delta {
            r#type: Some(delta::Type::NewElement(element)),
            ..
        })) = &mut message.r#type
            && let Some(element::Type::Dataframe(frame_proto)) = &mut element.r#type
        {
            frame_proto.columns = "c".repeat(2048);
        }
        start(&mut tree, "run2");
        let external = tree.ingest(message, 0).unwrap().unwrap();
        let Some(Change::Replace(replacement)) = &external.operations[0].change else {
            panic!("replace");
        };
        let content = replacement.content.as_ref().unwrap();
        assert!(content.data.is_empty());
        assert_eq!(content.payloads.len(), 1);
        assert_eq!(content.payloads[0].field_path, Vec::<u32>::new());
        let whole = tree.payload(&content.payloads[0].hash).unwrap();
        let element = Element::decode(whole.bytes.clone()).unwrap();
        let Some(element::Type::Dataframe(frame_proto)) = element.r#type else {
            panic!("dataframe");
        };
        assert_eq!(frame_proto.arrow_data.unwrap().data.len(), 4096);
    }
}

#[cfg(test)]
mod log_pin_tests {
    use super::*;
    use blitnoi_proto::{ArrowData, Dataframe, Delta, ForwardMsgMetadata};

    /// The index counts each reference that nodes, the journal, the open
    /// entry and effect pins hold, as a scan of them would.
    fn assert_blob_index(tree: &ReplicatedSession) {
        let mut expected: HashMap<String, usize> = HashMap::new();
        let nodes = tree.nodes.values().flat_map(|node| {
            node.content
                .iter()
                .chain(node.payloads.iter().map(|(_, blob)| blob))
        });
        let log = tree.log.iter().flat_map(|entry| entry.pins.iter());
        let open = tree.open.iter().flat_map(|open| open.pins.iter());
        let effects = tree.effect_pins.iter().map(|(_, blob)| blob);
        for blob in nodes.chain(log).chain(open).chain(effects) {
            let count = expected.entry(blob.hash.clone()).or_default();
            *count = count.saturating_add(1);
        }
        let actual: HashMap<String, usize> = tree
            .blobs
            .iter()
            .map(|(hash, (weak, count))| {
                assert!(weak.upgrade().is_some(), "an indexed blob is alive");
                (hash.clone(), *count)
            })
            .collect();
        assert_eq!(actual, expected);
    }

    fn table(seed: u8, path: u32) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: vec![0, path],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(Element {
                    r#type: Some(element::Type::Dataframe(Dataframe {
                        arrow_data: Some(ArrowData {
                            data: Bytes::from(vec![seed; 256 * 1024]),
                            styler: None,
                        }),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn new_session(run: &str) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                run: Some(blitnoi_proto::RunIdentity {
                    script_run_id: run.into(),
                    ..Default::default()
                }),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
            ..Default::default()
        }
    }

    #[test]
    fn payloads_are_served_only_while_this_page_references_them() {
        let store = Arc::new(ContentStore::new(256 * 1024 * 1024, 1000));
        let mut limits = crate::default_limits();
        limits.log_bytes = 16 * 1024 * 1024;
        limits.state_bytes = 64 * 1024 * 1024;
        let age = u64::from(limits.log_age_ms);
        let mut tree = ReplicatedSession::new("epoch".into(), limits, Arc::clone(&store)).unwrap();
        let mut other = ReplicatedSession::new("other".into(), limits, Arc::clone(&store)).unwrap();
        let first = blake3::hash(&vec![1_u8; 256 * 1024]).to_hex().to_string();
        let second = blake3::hash(&vec![2_u8; 256 * 1024]).to_hex().to_string();

        tree.ingest(new_session("run"), 0).unwrap();
        tree.ingest(table(1, 0), 0).unwrap();
        tree.ingest(table(1, 1), 0).unwrap();
        assert_blob_index(&tree);
        assert_eq!(tree.blobs[&first].1, 4, "two nodes and two journal pins");
        assert!(tree.payload(&first).is_some());

        // A snapshot and another page keep the first body alive in the
        // shared store; this page still serves it only through its own
        // references.
        let lease = tree.snapshot();
        other.ingest(new_session("other-run"), 0).unwrap();
        other.ingest(table(1, 0), 0).unwrap();
        tree.ingest(table(2, 0), 1).unwrap();
        tree.ingest(table(2, 1), 1).unwrap();
        assert_blob_index(&tree);
        assert!(tree.payload(&second).is_some());
        assert!(
            tree.payload(&first).is_some(),
            "the journal still replays the first body"
        );
        assert!(
            other.payload(&second).is_none(),
            "never shared across pages"
        );

        tree.seal();
        tree.expire_log(age + 2);
        assert_blob_index(&tree);
        assert!(tree.log.is_empty());
        assert!(lease.payload(&first).is_some(), "alive in the store");
        assert!(other.payload(&first).is_some());
        assert!(tree.payload(&first).is_none());
        assert!(tree.payload(&second).is_some());

        // A new run that leaves the tables out removes their nodes.
        tree.ingest(new_session("run2"), age + 3).unwrap();
        tree.ingest(
            ForwardMsg {
                r#type: Some(forward_msg::Type::ScriptFinished(
                    forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
                )),
                ..Default::default()
            },
            age + 3,
        )
        .unwrap();
        tree.seal();
        tree.expire_log(2 * age + 4);
        assert_blob_index(&tree);
        assert_eq!(tree.node_count(), 0);
        assert!(tree.payload(&second).is_none());
        assert!(tree.blobs.is_empty());

        // A new incarnation drops the journal and its pins.
        tree.ingest(new_session("run3"), 2 * age + 5).unwrap();
        tree.ingest(table(3, 0), 2 * age + 5).unwrap();
        let third = blake3::hash(&vec![3_u8; 256 * 1024]).to_hex().to_string();
        assert_eq!(tree.blobs[&third].1, 2, "the node and the open entry");
        tree.reincarnate("epoch2".into()).unwrap();
        assert_blob_index(&tree);
        assert!(tree.log.is_empty() && tree.open.is_none());
        assert_eq!(tree.blobs[&third].1, 1, "the node alone");
        drop(lease);
    }

    #[test]
    fn a_replaced_large_payload_is_not_retained_by_the_replay_log() {
        let store = Arc::new(ContentStore::new(256 * 1024 * 1024, 1000));
        let mut limits = crate::default_limits();
        limits.log_bytes = 2 * 1024 * 1024;
        limits.state_bytes = 64 * 1024 * 1024;
        let mut tree = ReplicatedSession::new("epoch".into(), limits, Arc::clone(&store)).unwrap();
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: "run".into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        let table = |seed: u8| ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: vec![0, 0],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(Element {
                    r#type: Some(element::Type::Dataframe(Dataframe {
                        arrow_data: Some(ArrowData {
                            data: Bytes::from(vec![seed; 8 * 1024 * 1024]),
                            styler: None,
                        }),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        };
        for seed in 1..=4 {
            tree.ingest(table(seed), u64::from(seed)).unwrap();
        }
        // Only the page's current table is alive: superseded bodies are not
        // pinned by the log, whose budget they exceed, and a reconnection
        // from before them takes a snapshot.
        assert!(
            store.resident_bytes() < 9 * 1024 * 1024,
            "{}",
            store.resident_bytes()
        );
        assert_eq!(tree.log_bytes(), 0);
        let before = wire::Revision {
            epoch: "epoch".into(),
            version: 2,
        };
        assert!(tree.replay(&before).is_none());
        // Small updates still replay.
        tree.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    delta_path: vec![0, 1],
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::Delta(Delta {
                    r#type: Some(delta::Type::NewElement(Element {
                        r#type: Some(element::Type::Markdown(blitnoi_proto::Markdown {
                            body: "text".into(),
                            ..Default::default()
                        })),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            },
            9,
        )
        .unwrap();
        let current = tree.revision();
        let from = wire::Revision {
            epoch: "epoch".into(),
            version: current.version - 1,
        };
        assert_eq!(tree.replay(&from).map(|updates| updates.len()), Some(1));
    }
}

#[cfg(test)]
mod run_boundary_tests {
    use super::*;
    use blitnoi_proto::{Delta, ForwardMsgMetadata, Markdown};

    fn new_session(run: &str) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                run: Some(blitnoi_proto::RunIdentity {
                    script_run_id: run.into(),
                    ..Default::default()
                }),
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::NewSession(NewSession {
                main_script_hash: "main".into(),
                page_script_hash: "page".into(),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn text(body: &str) -> ForwardMsg {
        ForwardMsg {
            metadata: Some(ForwardMsgMetadata {
                delta_path: vec![0, 0],
                ..Default::default()
            }),
            r#type: Some(forward_msg::Type::Delta(Delta {
                r#type: Some(delta::Type::NewElement(Element {
                    r#type: Some(element::Type::Markdown(Markdown {
                        body: body.into(),
                        ..Default::default()
                    })),
                    ..Default::default()
                })),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    fn tree() -> ReplicatedSession {
        ReplicatedSession::new(
            "epoch".into(),
            crate::default_limits(),
            Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000)),
        )
        .unwrap()
    }

    #[test]
    fn an_unchanged_rerun_sends_no_new_session_metadata() {
        let mut tree = tree();
        let first = tree.ingest(new_session("run-1"), 0).unwrap().unwrap();
        let kind4 = |update: &wire::Update| {
            update
                .operations
                .iter()
                .filter(|operation| {
                    matches!(&operation.change, Some(Change::Metadata(m)) if m.kind == 4)
                })
                .count()
        };
        assert_eq!(
            kind4(&first),
            1,
            "the first run carries the session metadata"
        );
        tree.ingest(text("hello"), 1).unwrap();
        // A second run of the same page with the same configuration: the run
        // boundary travels, the unchanged NewSession metadata does not (S-11).
        let second = tree.ingest(new_session("run-2"), 2).unwrap().unwrap();
        assert_eq!(kind4(&second), 0);
        assert!(second.operations.iter().any(|operation| {
            matches!(&operation.change, Some(Change::RunStarted(run)) if run.run_id == "run-2")
        }));
    }

    #[test]
    fn a_dropped_snapshot_lease_releases_its_pins() {
        let store = Arc::new(ContentStore::new(64 * 1024 * 1024, 40_000));
        let mut limits = crate::default_limits();
        limits.inline_bytes = 16;
        limits.log_bytes = 0;
        let mut tree = ReplicatedSession::new("epoch".into(), limits, Arc::clone(&store)).unwrap();
        tree.ingest(new_session("run-1"), 0).unwrap();
        tree.ingest(text(&"x".repeat(4096)), 1).unwrap();
        let resident = store.resident_bytes();
        assert!(resident >= 4096, "{resident}");
        // A snapshot in transfer pins the body; replacing the element keeps the
        // body alive for that transfer alone, and dropping the lease (commit,
        // timeout, cancellation or replacement) releases it.
        let lease = tree.snapshot();
        assert_eq!(lease.payloads().count(), 1);
        tree.ingest(text("short"), 2).unwrap();
        assert!(
            store.resident_bytes() >= 4096,
            "pinned while the transfer lasts"
        );
        drop(lease);
        assert!(store.resident_bytes() < 4096, "{}", store.resident_bytes());
    }
}

#[cfg(test)]
mod widget_patch_tests {
    use super::*;
    use blitnoi_proto::widget_state;

    fn widget(id: &str, value: i64) -> WidgetState {
        WidgetState {
            id: id.into(),
            value: Some(widget_state::Value::IntValue(value)),
        }
    }

    #[test]
    fn a_patch_applies_to_the_widget_state_the_browser_holds() {
        let mut tree = ReplicatedSession::new(
            "epoch".into(),
            crate::default_limits(),
            Arc::new(ContentStore::new(1 << 20, 1000)),
        )
        .unwrap();
        tree.set_widgets(
            WidgetStates {
                widgets: vec![widget("a", 1), widget("b", 2), widget("c", 3)],
            },
            0,
        )
        .unwrap();
        let at = tree.revision();
        let patched = tree
            .patched_widgets(
                Some(&at),
                vec![widget("b", 20), widget("d", 4)],
                &["c".into()],
            )
            .unwrap();
        let mut ids: Vec<_> = patched.widgets.iter().map(|w| w.id.as_str()).collect();
        ids.sort_unstable();
        assert_eq!(ids, ["a", "b", "d"]);
        assert_eq!(
            patched.widgets.iter().find(|w| w.id == "b").unwrap().value,
            Some(widget_state::Value::IntValue(20))
        );
        // A later revision without widget changes is still a valid base.
        let later = wire::Revision {
            epoch: "epoch".into(),
            version: at.version + 5,
        };
        assert!(tree.patched_widgets(Some(&later), vec![], &[]).is_some());
        // A base before the last widget change, another epoch, or no base at
        // all cannot be reconstructed.
        let stale = wire::Revision {
            epoch: "epoch".into(),
            version: at.version - 1,
        };
        assert!(tree.patched_widgets(Some(&stale), vec![], &[]).is_none());
        let other = wire::Revision {
            epoch: "other".into(),
            version: at.version,
        };
        assert!(tree.patched_widgets(Some(&other), vec![], &[]).is_none());
        assert!(tree.patched_widgets(None, vec![], &[]).is_none());
        // Setting the same state again changes nothing, so the base holds.
        tree.set_widgets(tree.widget_states().clone(), 1).unwrap();
        assert!(tree.patched_widgets(Some(&at), vec![], &[]).is_some());
        tree.set_widgets(
            WidgetStates {
                widgets: vec![widget("a", 9)],
            },
            2,
        )
        .unwrap();
        assert!(tree.patched_widgets(Some(&at), vec![], &[]).is_none());
    }
}
