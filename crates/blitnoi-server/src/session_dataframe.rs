// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Lazy selections resolve to immutable, session-authorized blob references.
use std::collections::VecDeque;
use std::sync::{Arc, LazyLock};

use axum::extract::{Path, State};
use axum::http::{HeaderMap, StatusCode, header::CACHE_CONTROL};
use axum::response::{IntoResponse as _, Response};
use blitnoi_delta::{Blob, Error, ReplicatedSession};
use blitnoi_proto::{
    ArrowData, DataframeChunkRequestPayload, DataframeChunkResponsePayload, sort_state,
};
use bytes::Bytes;
use prost::Message as _;
use tokio::sync::Semaphore;

use crate::script::ScriptRunner;
use crate::session::App;
use crate::session_payload::authorized_replica;
use crate::session_replica::{CONTENT, MEMORY};

const MAX_CHUNK: usize = 8 * 1024 * 1024;
const RETENTION_MS: u64 = 120_000;
/// `blitnoi.protocol.chunkRetainedBytes`: resolved chunks a session retains.
fn max_retained() -> usize {
    crate::session_limits::protocol_limits().chunk_retained_bytes
}
/// How long a selection waits for a checkpoint save or a runtime rebuild
/// before reporting the runtime unavailable: saves last milliseconds and most
/// rebuilds a second or two, which must not fail the cells a viewer scrolls to.
const BARRIER_WAIT: std::time::Duration = std::time::Duration::from_secs(5);
static WORK: LazyLock<Arc<Semaphore>> = LazyLock::new(|| {
    Arc::new(Semaphore::new(
        crate::session_limits::protocol_limits().chunk_workers,
    ))
});

struct Chunk {
    key: u64,
    generation: u64,
    selection: DataframeChunkRequestPayload,
    blob: Arc<Blob>,
    expires: u64,
}

#[derive(Default)]
pub(crate) struct Chunks(VecDeque<Chunk>, u64);

/// Server checkpoint metadata; the browser wire protocol is unchanged.
#[derive(Clone, prost::Message)]
pub(crate) struct SavedChunk {
    #[prost(uint64, tag = "1")]
    key: u64,
    #[prost(uint64, tag = "2")]
    generation: u64,
    #[prost(message, optional, tag = "3")]
    selection: Option<DataframeChunkRequestPayload>,
    #[prost(string, tag = "4")]
    hash: String,
    #[prost(bytes = "bytes", tag = "5")]
    data: Bytes,
    #[prost(uint64, tag = "6")]
    expires_unix_ms: u64,
}

impl Chunks {
    pub(crate) const fn revision(&self) -> u64 {
        self.1
    }
    pub(crate) fn checkpoint(
        &self,
        tree: &ReplicatedSession,
        now: u64,
        unix_ms: u64,
    ) -> Vec<SavedChunk> {
        self.0
            .iter()
            .filter(|c| {
                c.expires > now && tree.has_lazy_source(c.key, c.generation, &c.selection.source_id)
            })
            .map(|c| SavedChunk {
                key: c.key,
                generation: c.generation,
                selection: Some(c.selection.clone()),
                hash: c.blob.hash.clone(),
                data: c.blob.transfer(),
                expires_unix_ms: unix_ms.saturating_add(c.expires.saturating_sub(now)),
            })
            .collect()
    }

    pub(crate) fn restore(
        saved: Vec<SavedChunk>,
        tree: &ReplicatedSession,
        now: u64,
        unix_ms: u64,
    ) -> Result<Self, Error> {
        if saved.len() > 128 {
            return Err(Error::ResourceExhausted);
        }
        let mut chunks = Self::default();
        let mut retained = 0_usize;
        for chunk in saved {
            let selection = chunk.selection.ok_or(Error::InvalidMessage)?;
            retained = retained
                .saturating_add(chunk.data.len())
                .saturating_add(selection.encoded_len())
                .saturating_add(512);
            if retained > max_retained() || chunk.data.len() > MAX_CHUNK + 1024 {
                return Err(Error::ResourceExhausted);
            }
            if !valid_selection(&selection)
                || !tree.has_lazy_source(chunk.key, chunk.generation, &selection.source_id)
                || chunk.hash != blake3::hash(&chunk.data).to_hex().as_str()
            {
                return Err(Error::InvalidMessage);
            }
            #[expect(
                clippy::map_err_ignore,
                reason = "a chunk that does not decode is an invalid message, whatever the decoder saw"
            )]
            let response = DataframeChunkResponsePayload::decode(chunk.data.clone())
                .map_err(|_| Error::InvalidMessage)?;
            if response.source_id != selection.source_id
                || response.offset != selection.offset
                || response.end_of_stream
                || response.arrow_data.as_ref().is_none_or(|a| {
                    a.data.is_empty() || a.data.len() > MAX_CHUNK || a.styler.is_some()
                })
                || chunks.0.iter().any(|c| {
                    c.key == chunk.key
                        && c.generation == chunk.generation
                        && c.selection == selection
                })
            {
                return Err(Error::InvalidMessage);
            }
            if chunk.expires_unix_ms <= unix_ms {
                continue;
            }
            // A protobuf Bytes field can retain the entire checkpoint buffer.
            // Detach it so the content-store charge covers what stays alive.
            let blob = CONTENT.intern(Bytes::copy_from_slice(&chunk.data))?;
            chunks.0.push_back(Chunk {
                key: chunk.key,
                generation: chunk.generation,
                selection,
                blob,
                expires: now.saturating_add(
                    chunk
                        .expires_unix_ms
                        .saturating_sub(unix_ms)
                        .min(RETENTION_MS),
                ),
            });
        }
        Ok(chunks)
    }

    pub(crate) fn retained_bytes(&self) -> usize {
        self.0
            .iter()
            .map(|c| {
                c.blob
                    .bytes
                    .len()
                    .saturating_add(c.selection.encoded_len())
                    .saturating_add(512)
            })
            .sum()
    }

    pub(crate) fn payload(
        &self,
        hash: &str,
        tree: &ReplicatedSession,
        now: u64,
    ) -> Option<Arc<Blob>> {
        self.0
            .iter()
            .find(|c| {
                c.blob.hash == hash
                    && c.expires > now
                    && tree.has_lazy_source(c.key, c.generation, &c.selection.source_id)
            })
            .map(|c| Arc::clone(&c.blob))
    }

    fn prune(&mut self, tree: &ReplicatedSession, now: u64) {
        let before = self.0.len();
        self.0.retain(|c| {
            c.expires > now && tree.has_lazy_source(c.key, c.generation, &c.selection.source_id)
        });
        if self.0.len() != before {
            self.1 = self.1.saturating_add(1);
        }
    }
}

/// Wait, bounded, until the replica is neither saving nor rebuilding its
/// runtime. A save barrier forbids publishing new references; a rebuilding
/// runtime cannot compute them. Returns false if the wait ran out.
async fn await_barriers(replica: &crate::session_replica::Replica) -> bool {
    #[expect(
        clippy::arithmetic_side_effects,
        reason = "a clock's now plus five seconds is far from the end of its range"
    )]
    let deadline = tokio::time::Instant::now() + BARRIER_WAIT;
    loop {
        let changed = replica.changed.notified();
        {
            let state = replica.lock();
            if !state.saving && !state.recovering {
                return true;
            }
        }
        if tokio::time::timeout_at(deadline, changed).await.is_err() {
            let state = replica.lock();
            return !state.saving && !state.recovering;
        }
    }
}

fn failure(status: StatusCode, code: &'static str) -> Response {
    crate::session_metrics::count(crate::session_metrics::DATAFRAME_REQUESTS, code);
    (status, [(CACHE_CONTROL, "no-store")], code).into_response()
}

/// The runner's outcome codes keep their meaning on the wire; anything else
/// is reported as an unverifiable revision rather than as a source fault.
fn failure_for(code: &str) -> Response {
    match code {
        "invalid_selection" => failure(StatusCode::BAD_REQUEST, "invalid_selection"),
        "resource_exhausted" => failure(StatusCode::PAYLOAD_TOO_LARGE, "resource_exhausted"),
        "dataframe_source_unavailable" => failure(
            StatusCode::SERVICE_UNAVAILABLE,
            "dataframe_source_unavailable",
        ),
        "dataframe_revision_changed" => failure(StatusCode::CONFLICT, "dataframe_revision_changed"),
        _ => failure(StatusCode::CONFLICT, "dataframe_revision_unavailable"),
    }
}

fn reference(scope: &str, blob: &Blob, outcome: &'static str) -> Response {
    crate::session_metrics::count(crate::session_metrics::DATAFRAME_REQUESTS, outcome);
    (
        [(CACHE_CONTROL, "no-store")],
        axum::Json(serde_json::json!({
            "hash": blob.hash, "size": blob.bytes.len(), "contentType": "application/x-protobuf",
            "url": format!("_blitnoi/blob/{scope}/{}", blob.hash), "fieldPath": []
        })),
    )
        .into_response()
}

const MAX_PROJECTED_COLUMNS: usize = 256;

fn valid_selection(selection: &DataframeChunkRequestPayload) -> bool {
    let columns = &selection.blitnoi_columns;
    !selection.source_id.is_empty()
        && selection.source_id.len() <= 128
        && selection.limit > 0
        && selection.limit <= 10_000
        && selection.offset <= 9_007_199_254_740_991
        && columns.len() <= MAX_PROJECTED_COLUMNS
        && columns.iter().enumerate().all(|(i, c)| {
            !c.is_empty() && c.len() <= 1024 && columns.iter().take(i).all(|seen| seen != c)
        })
        && selection.sort.as_ref().is_none_or(|sort| {
            !sort.column.is_empty()
                && sort.column.len() <= 1024
                && [
                    i32::from(sort_state::SortDirection::Ascending),
                    i32::from(sort_state::SortDirection::Descending),
                ]
                .contains(&sort.direction)
        })
}

#[expect(
    clippy::too_many_lines,
    reason = "the steps of a resolution, in the order they are taken"
)]
pub(crate) async fn resolve(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path(scope): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let Some(replica) = authorized_replica(&app, &runner, &scope, &headers, false).await else {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    };
    let number = |name: &str| -> Option<u64> { headers.get(name)?.to_str().ok()?.parse().ok() };
    let (Some(key), Some(generation)) = (number("x-blitnoi-node"), number("x-blitnoi-generation"))
    else {
        return failure(StatusCode::BAD_REQUEST, "invalid_selection");
    };
    let Ok(selection) = DataframeChunkRequestPayload::decode(body) else {
        return failure(StatusCode::BAD_REQUEST, "invalid_selection");
    };
    if !valid_selection(&selection) {
        return failure(StatusCode::BAD_REQUEST, "invalid_selection");
    }
    let settled = await_barriers(&replica).await;
    {
        let mut state = replica.lock();
        if state.tree.revision().epoch != scope || state.fault.is_some() {
            return failure(StatusCode::NOT_FOUND, "content_unavailable");
        }
        if !state
            .tree
            .has_lazy_source(key, generation, &selection.source_id)
        {
            return failure(StatusCode::CONFLICT, "dataframe_revision_changed");
        }
        // No capacity is evicted out from under a reference already returned.
        let mut chunks = std::mem::take(&mut state.chunks);
        chunks.prune(&state.tree, replica.now());
        state.chunks = chunks;
        if let Some(chunk) = state
            .chunks
            .0
            .iter_mut()
            .find(|c| c.key == key && c.generation == generation && c.selection == selection)
        {
            chunk.expires = replica.now().saturating_add(RETENTION_MS);
            let response = reference(&scope, &chunk.blob, "reused");
            state.chunks.1 = state.chunks.1.saturating_add(1);
            return response;
        }
        if !settled
            || state.saving
            || state.recovering
            || (!state.tree.runtime_ready() && !state.running)
        {
            return failure(StatusCode::SERVICE_UNAVAILABLE, "runtime_unavailable");
        }
        if state.chunks.0.len() >= 128 || state.chunks.retained_bytes() >= max_retained() {
            return failure(StatusCode::TOO_MANY_REQUESTS, "resource_exhausted");
        }
    }
    let (Ok(global), Ok(local), Ok(memory)) = (
        Arc::clone(&WORK).try_acquire_owned(),
        Arc::clone(&replica.chunk_work).try_acquire_owned(),
        MEMORY.reserve(MAX_CHUNK * 3),
    ) else {
        return failure(StatusCode::TOO_MANY_REQUESTS, "resource_exhausted");
    };
    let Some(session) = headers
        .get("x-blitnoi-session")
        .and_then(|s| s.to_str().ok())
        .map(str::to_owned)
    else {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    };
    let requested = selection.clone();
    let source_runner = Arc::clone(&runner);
    // A disconnected HTTP caller cannot release the CPU/memory permits while
    // opaque source work is still executing on a blocking thread.
    let loaded = tokio::task::spawn_blocking(move || {
        let _permits = (global, local);
        let sort = requested.sort.map(|s| {
            (
                s.column,
                s.direction == i32::from(sort_state::SortDirection::Descending),
            )
        });
        (
            source_runner.load_dataframe_chunk_revision(
                &session,
                &requested.source_id,
                requested.offset,
                requested.limit,
                sort,
                requested.blitnoi_columns,
            ),
            memory,
        )
    })
    .await;
    let Ok((loaded, _memory)) = loaded else {
        return failure(
            StatusCode::SERVICE_UNAVAILABLE,
            "dataframe_source_unavailable",
        );
    };
    let (data, offset) = match loaded {
        Ok(value) => value,
        Err(code) => return failure_for(&code),
    };
    if data.len() > MAX_CHUNK || offset != selection.offset {
        return failure(StatusCode::PAYLOAD_TOO_LARGE, "invalid_chunk");
    }
    if authorized_replica(&app, &runner, &scope, &headers, false)
        .await
        .is_none()
    {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    }
    let bytes = DataframeChunkResponsePayload {
        source_id: selection.source_id.clone(),
        offset,
        end_of_stream: false,
        arrow_data: Some(ArrowData {
            data: data.into(),
            styler: None,
        }),
    }
    .encode_to_vec();
    // A save that started during materialization ends within the wait; the
    // reference is then published against the state it will be saved with.
    let settled_now = await_barriers(&replica).await;
    let mut state = replica.lock();
    if state.tree.revision().epoch != scope || state.fault.is_some() {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    }
    if !settled_now || state.saving {
        return failure(StatusCode::SERVICE_UNAVAILABLE, "runtime_unavailable");
    }
    if !state
        .tree
        .has_lazy_source(key, generation, &selection.source_id)
        || state.recovering
    {
        return failure(StatusCode::CONFLICT, "dataframe_revision_changed");
    }
    if let Some(chunk) = state
        .chunks
        .0
        .iter_mut()
        .find(|c| c.key == key && c.generation == generation && c.selection == selection)
    {
        chunk.expires = replica.now().saturating_add(RETENTION_MS);
        let response = reference(&scope, &chunk.blob, "reused");
        state.chunks.1 = state.chunks.1.saturating_add(1);
        return response;
    }
    if state.chunks.0.len() >= 128
        || state
            .chunks
            .retained_bytes()
            .saturating_add(bytes.len().saturating_add(2048))
            > max_retained()
        || state
            .reserve_work(bytes.len().saturating_add(2048))
            .is_err()
    {
        return failure(StatusCode::TOO_MANY_REQUESTS, "resource_exhausted");
    }
    let Ok(blob) = CONTENT.intern(bytes.into()) else {
        return failure(StatusCode::TOO_MANY_REQUESTS, "resource_exhausted");
    };
    let response = reference(&scope, &blob, "resolved");
    state.chunks.0.push_back(Chunk {
        key,
        generation,
        selection,
        blob,
        expires: replica.now().saturating_add(RETENTION_MS),
    });
    state.chunks.1 = state.chunks.1.saturating_add(1);
    response
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> (ReplicatedSession, Chunks) {
        let tree = crate::session_checkpoint::tests::dataframe_tree();
        let node = tree.snapshot().snapshot.nodes[0].clone();
        let selection = DataframeChunkRequestPayload {
            source_id: "dataset".into(),
            offset: 1000,
            limit: 2,
            ..Default::default()
        };
        let bytes = DataframeChunkResponsePayload {
            source_id: selection.source_id.clone(),
            offset: 1000,
            arrow_data: Some(ArrowData {
                data: Bytes::from_static(b"arrow"),
                ..Default::default()
            }),
            ..Default::default()
        }
        .encode_to_vec();
        let blob = CONTENT.intern(bytes.into()).unwrap();
        let chunks = Chunks(
            VecDeque::from([Chunk {
                key: node.key,
                generation: node.generation,
                selection,
                blob,
                expires: 1000,
            }]),
            1,
        );
        (tree, chunks)
    }

    #[test]
    fn checkpoint_expiry_includes_time_spent_without_a_runtime() {
        let (tree, chunks) = fixture();
        let saved = chunks.checkpoint(&tree, 500, 10000);
        let hash = saved[0].hash.clone();
        let restored = Chunks::restore(saved.clone(), &tree, 10, 10200).unwrap();
        assert!(restored.payload(&hash, &tree, 309).is_some());
        assert!(restored.payload(&hash, &tree, 310).is_none());
        let expired = Chunks::restore(saved, &tree, 10, 10500).unwrap();
        assert_eq!(expired.retained_bytes(), 0);
        assert!(chunks.checkpoint(&tree, 1000, 20000).is_empty());
    }

    #[test]
    fn checkpoint_rejects_corrupt_or_unbound_chunks() {
        let (tree, chunks) = fixture();
        let saved = chunks.checkpoint(&tree, 500, 10000);
        for kind in 0..7 {
            let mut invalid = saved.clone();
            let chunk = &mut invalid[0];
            match kind {
                0 => chunk.generation += 1,
                1 => chunk.hash = "f".repeat(64),
                2 => chunk.selection.as_mut().unwrap().offset += 1,
                3 => chunk.selection.as_mut().unwrap().limit = 0,
                4 => chunk.selection = None,
                5 => {
                    chunk.data = Bytes::from_static(b"invalid protobuf");
                    chunk.hash = blake3::hash(&chunk.data).to_hex().to_string();
                }
                _ => invalid.push(invalid[0].clone()),
            }
            assert!(
                Chunks::restore(invalid, &tree, 0, 10000).is_err(),
                "case {kind}"
            );
        }
        assert!(matches!(
            Chunks::restore(vec![saved[0].clone(); 129], &tree, 0, 10000),
            Err(Error::ResourceExhausted)
        ));
        let mut too_large = saved;
        too_large[0].data = vec![0; MAX_CHUNK + 1025].into();
        assert!(matches!(
            Chunks::restore(too_large, &tree, 0, 10000),
            Err(Error::ResourceExhausted)
        ));
    }

    #[test]
    fn changed_binding_drops_checkpoint_references_and_updates_retention_revision() {
        let (mut tree, mut chunks) = fixture();
        let original = chunks.revision();
        // A changed source generation cannot be carried into a checkpoint.
        tree.ingest(
            blitnoi_proto::ForwardMsg {
                metadata: Some(blitnoi_proto::ForwardMsgMetadata {
                    delta_path: vec![0, 0],
                    ..Default::default()
                }),
                r#type: Some(blitnoi_proto::forward_msg::Type::Delta(
                    blitnoi_proto::Delta {
                        r#type: Some(blitnoi_proto::delta::Type::NewElement(
                            blitnoi_proto::Element {
                                r#type: Some(blitnoi_proto::element::Type::Markdown(
                                    blitnoi_proto::Markdown {
                                        body: "replaced".into(),
                                        ..Default::default()
                                    },
                                )),
                                ..Default::default()
                            },
                        )),
                        ..Default::default()
                    },
                )),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        assert!(chunks.checkpoint(&tree, 500, 10000).is_empty());
        chunks.prune(&tree, 500);
        assert_eq!(chunks.retained_bytes(), 0);
        assert_ne!(chunks.revision(), original);
    }
}
