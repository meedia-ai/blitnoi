// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
use std::collections::{BTreeMap, HashMap, VecDeque};

use prost::Message as _;

use crate::{Error, to_usize, wire};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Admission {
    New(wire::CommandOutcome),
    Duplicate(wire::CommandOutcome),
}

#[derive(Debug)]
struct Record {
    fingerprint: blake3::Hash,
    /// Boxed: a record lives in a `BTreeMap` node next to ten others, and
    /// a finished one only keeps its fingerprint and outcome.
    command: Option<Box<wire::Command>>,
    outcome: wire::CommandOutcome,
    executing: bool,
    updated: u64,
    bytes: usize,
    /// The command's encoded length while it awaits its terminal outcome,
    /// zero after: what the browser counts against `pending_command_bytes`.
    wire: usize,
}

#[derive(Debug, Default)]
struct Client {
    accepted: u64,
    handled: u64,
    delivered: u64,
    /// The delivery of a `widget_base_stale` rejection: until the browser
    /// handled it, its reruns were sent before it knew, and are rejected.
    stale: u64,
    records: BTreeMap<u64, Record>,
}

/// Bounded command admission with immutable retries and ordered event barriers.
///
/// Identity registration is for freshly generated server IDs, not arbitrary
/// client-supplied names. Reconnection only looks up an existing registration.
///
/// The pending limits bound the commands awaiting their terminal outcome, by
/// count and encoded length, as the browser counts those it sent without one:
/// a command the browser let go is never refused for a measure it cannot
/// know. The decoded memory is accounted apart ([`Self::retained_bytes`]),
/// and records of every state are bounded by four times the pending count.
#[derive(Debug)]
pub struct Commands {
    clients: HashMap<String, Client>,
    pending: VecDeque<(String, u64)>,
    count: usize,
    bytes: usize,
    /// Records awaiting their terminal outcome, and their encoded bytes.
    open: usize,
    open_wire: usize,
    max_count: usize,
    max_bytes: usize,
    /// Records of every state: those awaiting their outcome, within the
    /// pending limits, and finished ones awaiting the browser's
    /// acknowledgement, which it sends within milliseconds: four times the
    /// pending count in all.
    max_records: usize,
    retention_ms: u64,
}

impl Commands {
    /// Includes reserved terminal records even while their command is running.
    #[must_use]
    pub fn accounted_bytes(&self) -> usize {
        self.bytes
            .saturating_add(self.clients.len().saturating_mul(512))
            .saturating_add(self.pending.capacity().saturating_mul(160))
    }
    #[must_use]
    pub fn new(limits: &wire::Limits) -> Self {
        Self {
            clients: HashMap::new(),
            pending: VecDeque::new(),
            count: 0,
            bytes: 0,
            open: 0,
            open_wire: 0,
            max_count: to_usize(limits.pending_commands),
            max_records: to_usize(limits.pending_commands).saturating_mul(4),
            max_bytes: usize::try_from(limits.pending_command_bytes).unwrap_or(usize::MAX),
            retention_ms: u64::from(limits.outcome_age_ms),
        }
    }

    /// Register a freshly generated client instance.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for an empty, overlong or known ID, and
    /// [`Error::ResourceExhausted`] when eight clients still hold work.
    pub fn register(&mut self, id: String) -> Result<(), Error> {
        if id.is_empty() || id.len() > 128 || self.clients.contains_key(&id) {
            return Err(Error::InvalidMessage);
        }
        if self.clients.len() >= 8 {
            // An incarnation with no retained work may be forgotten. An old
            // retry then gets unknown_client, never a fresh sequence space.
            self.clients.retain(|_, client| !client.records.is_empty());
        }
        if self.clients.len() >= 8 {
            return Err(Error::ResourceExhausted);
        }
        self.clients.insert(id, Client::default());
        Ok(())
    }

    #[must_use]
    pub fn accepted(&self, id: &str) -> Option<u64> {
        self.clients.get(id).map(|client| client.accepted)
    }

    #[must_use]
    pub fn handled(&self, id: &str) -> Option<u64> {
        self.clients.get(id).map(|client| client.handled)
    }

    /// Accepted sequences whose records remain, outcomes still to deliver
    /// or to acknowledge. A browser waiting on any other accepted sequence
    /// waits on a result expiry removed.
    #[must_use]
    pub fn retained(&self, id: &str) -> Vec<u64> {
        self.clients.get(id).map_or_else(Vec::new, |client| {
            client
                .records
                .range(..=client.accepted)
                .map(|(seq, _)| *seq)
                .collect()
        })
    }

    /// Memory needed by a captured command, including decoded containers.
    /// Call before allocating journal entries or replacing widget state.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for a rerun with cached message hashes or
    /// duplicate widget IDs, and for a widget patch without a base or state,
    /// with too many changes, or with duplicate IDs.
    pub fn admission_bytes(command: &wire::Command) -> Result<usize, Error> {
        Self::check_values(command)?;
        let extra = match command.request.as_ref() {
            Some(wire::command::Request::Rerun(value)) => {
                if !value.cached_message_hashes.is_empty() {
                    return Err(Error::InvalidMessage);
                }
                if let Some(states) = &value.widget_states {
                    let mut ids = std::collections::HashSet::new();
                    if states
                        .widgets
                        .iter()
                        .any(|state| state.id.is_empty() || !ids.insert(&state.id))
                    {
                        return Err(Error::InvalidMessage);
                    }
                    crate::widgets::retained_bytes(states)
                } else {
                    0
                }
            }
            Some(wire::command::Request::WidgetPatch(patch)) => {
                let state = patch.state.as_ref().ok_or(Error::InvalidMessage)?;
                if patch.base.is_none()
                    || state.widget_states.is_some()
                    || !state.cached_message_hashes.is_empty()
                    || patch.changes.len() > 100_000
                    || patch.removals.len() > 100_000
                {
                    return Err(Error::InvalidMessage);
                }
                let mut ids = std::collections::HashSet::new();
                if patch
                    .changes
                    .iter()
                    .map(|change| change.id.as_str())
                    .chain(patch.removals.iter().map(String::as_str))
                    .any(|id| id.is_empty() || !ids.insert(id))
                {
                    return Err(Error::InvalidMessage);
                }
                // The reconstructed state is bounded by the retained state plus
                // the changes; the retained part is already accounted.
                crate::widgets::retained_bytes(&blitnoi_proto::WidgetStates {
                    widgets: patch.changes.clone(),
                })
                .saturating_add(
                    patch
                        .removals
                        .iter()
                        .map(|id| id.len().saturating_add(32))
                        .sum(),
                )
            }
            Some(wire::command::Request::FileUrls(value)) => {
                value.file_names.capacity().saturating_mul(32)
            }
            _ => 0,
        };
        Ok(command
            .encoded_len()
            .saturating_add(extra)
            .saturating_add(command.values.capacity().saturating_mul(128))
            .saturating_add(256))
    }

    /// The most widget values one command may send apart.
    pub const MAX_VALUES: usize = 1024;

    /// A command's value references: on a rerun or a widget patch only, at
    /// most [`Self::MAX_VALUES`], each naming a widget the command does not
    /// also carry inline, once, with a BLAKE3 hash in lowercase hexadecimal
    /// and a size.
    fn check_values(command: &wire::Command) -> Result<(), Error> {
        if command.values.is_empty() {
            return Ok(());
        }
        let Some((_, inline)) = rerun_parts(command) else {
            return Err(Error::InvalidMessage);
        };
        if command.values.len() > Self::MAX_VALUES {
            return Err(Error::InvalidMessage);
        }
        let removals = match command.request.as_ref() {
            Some(wire::command::Request::WidgetPatch(patch)) => patch.removals.as_slice(),
            _ => &[],
        };
        let mut ids = std::collections::HashSet::new();
        for value in &command.values {
            if value.widget_id.is_empty()
                || value.widget_id.len() > 4096
                || value.size == 0
                || !is_hash(&value.hash)
                || !ids.insert(value.widget_id.as_str())
                || inline.iter().any(|state| state.id == value.widget_id)
                || removals.contains(&value.widget_id)
            {
                return Err(Error::InvalidMessage);
            }
        }
        Ok(())
    }

    /// The encoded length a command counts against `pending_command_bytes`:
    /// the browser's measure.
    #[must_use]
    pub fn wire_bytes(command: &wire::Command) -> usize {
        command.encoded_len()
    }

    /// A terminal outcome has reserved capacity before the command can run.
    ///
    /// # Errors
    ///
    /// [`Error::UnknownClient`] for an unregistered client or a retry of a
    /// forgotten command, [`Error::InvalidMessage`] for an empty command,
    /// [`Error::ConflictingCommand`] for a retry that differs from the
    /// original, [`Error::SequenceGap`] for a sequence that skips one,
    /// [`Error::ResourceExhausted`] beyond the bound of the records, and
    /// [`Error::RevisionExhausted`] when the delivery sequence runs out.
    ///
    /// A command beyond the pending limits is not admitted: it is refused,
    /// as [`Self::refuse`] does, with `resource_exhausted`.
    pub fn admit(&mut self, command: wire::Command, now: u64) -> Result<Admission, Error> {
        self.take(command, now, None)
    }

    /// Takes the next command of its client without running it: a terminal
    /// `rejected` outcome with `code`, which the browser receives as that of
    /// any command, its sequence accepted so that the next one follows. A
    /// command the server cannot hold fails alone, not its session. The
    /// returned admission carries the rejection.
    ///
    /// # Errors
    ///
    /// Those of [`Self::admit`].
    pub fn refuse(
        &mut self,
        command: wire::Command,
        code: &'static str,
        now: u64,
    ) -> Result<Admission, Error> {
        if code.len() > 96 {
            return Err(Error::InvalidMessage);
        }
        self.take(command, now, Some(code))
    }

    fn take(
        &mut self,
        command: wire::Command,
        now: u64,
        refusal: Option<&'static str>,
    ) -> Result<Admission, Error> {
        let client = self
            .clients
            .get_mut(&command.client_instance_id)
            .ok_or(Error::UnknownClient)?;
        if command.seq == 0 || (command.request.is_none() && command.client_storage.is_none()) {
            return Err(Error::InvalidMessage);
        }
        let bytes = Self::admission_bytes(&command)?;
        let wire_bytes = Self::wire_bytes(&command);
        let encoded = command.encode_to_vec();
        let fingerprint = blake3::hash(&encoded);
        if command.seq <= client.accepted {
            let record = client
                .records
                .get(&command.seq)
                .ok_or(Error::UnknownClient)?;
            return if record.fingerprint == fingerprint {
                Ok(Admission::Duplicate(record.outcome.clone()))
            } else {
                Err(Error::ConflictingCommand)
            };
        }
        if client.accepted.checked_add(1) != Some(command.seq) {
            return Err(Error::SequenceGap);
        }
        if self.count >= self.max_records {
            return Err(Error::ResourceExhausted);
        }
        let refusal = refusal.or_else(|| {
            (self.open >= self.max_count
                || wire_bytes > self.max_bytes.saturating_sub(self.open_wire))
            .then_some("resource_exhausted")
        });
        let delivery_seq = client
            .delivered
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        let outcome = wire::CommandOutcome {
            client_instance_id: command.client_instance_id.clone(),
            seq: command.seq,
            status: if refusal.is_some() {
                wire::command_outcome::Status::Rejected
            } else {
                wire::command_outcome::Status::Accepted
            }
            .into(),
            code: refusal.unwrap_or_default().into(),
            expected_seq: command.seq.checked_add(1).unwrap_or(0),
            delivery_seq,
        };
        client.delivered = delivery_seq;
        client.accepted = command.seq;
        // A sequence rejected as a gap before the browser reached it: the
        // rejection record gives way to this one, accounted once.
        if let Some(previous) = client.records.remove(&command.seq) {
            self.count = self.count.saturating_sub(1);
            self.bytes = self.bytes.saturating_sub(previous.bytes);
        }
        if refusal.is_some() {
            client.records.insert(
                command.seq,
                Record {
                    fingerprint,
                    command: None,
                    outcome: outcome.clone(),
                    executing: false,
                    updated: now,
                    bytes: 256,
                    wire: 0,
                },
            );
            self.count = self.count.saturating_add(1);
            self.bytes = self.bytes.saturating_add(256);
            return Ok(Admission::New(outcome));
        }
        self.pending
            .push_back((command.client_instance_id.clone(), command.seq));
        client.records.insert(
            command.seq,
            Record {
                fingerprint,
                command: Some(Box::new(command)),
                outcome: outcome.clone(),
                executing: false,
                updated: now,
                bytes,
                wire: wire_bytes,
            },
        );
        self.count = self.count.saturating_add(1);
        self.bytes = self.bytes.saturating_add(bytes);
        self.open = self.open.saturating_add(1);
        self.open_wire = self.open_wire.saturating_add(wire_bytes);
        Ok(Admission::New(outcome))
    }

    /// The dispatcher calls this only when runtime readiness and the preceding
    /// event barrier permit execution. It must not feed two events into the
    /// runner's coalescing rerun slot at once.
    pub fn next_command(&mut self, now: u64) -> Option<wire::Command> {
        while let Some((id, seq)) = self.pending.pop_front() {
            let Some(record) = self
                .clients
                .get_mut(&id)
                .and_then(|client| client.records.get_mut(&seq))
            else {
                continue;
            };
            if record.outcome.status != i32::from(wire::command_outcome::Status::Accepted) {
                continue;
            }
            record.executing = true;
            record.updated = now;
            return record.command.take().map(|command| *command);
        }
        None
    }

    /// The rerun waiting right behind `current`, which `current` is then
    /// replaced by, when `current` is a value-only rerun (S-19): it carries no
    /// event, so the newer rerun's values, which the browser took after it,
    /// make it obsolete, as Streamlit coalesces a pending rerun. A rerun that
    /// carries an event (a click, a submission), or the browser's storage
    /// report, is a barrier and runs. `current` gets the `superseded` outcome;
    /// the newer one is returned, ready to run in its place.
    ///
    /// # Errors
    ///
    /// Those of [`Commands::finish`].
    pub fn supersede(
        &mut self,
        current: &wire::Command,
        now: u64,
    ) -> Result<Option<wire::Command>, Error> {
        let Some((state, widgets)) = rerun_parts(current) else {
            return Ok(None);
        };
        if current.client_storage.is_some()
            || state.is_history_navigation
            || widgets.iter().any(is_event)
            || current.values.iter().any(|value| value.event)
        {
            return Ok(None);
        }
        let Some((id, seq)) = self.pending.front().cloned() else {
            return Ok(None);
        };
        if id != current.client_instance_id {
            return Ok(None);
        }
        let Some(record) = self
            .clients
            .get_mut(&id)
            .and_then(|client| client.records.get_mut(&seq))
        else {
            return Ok(None);
        };
        let follows = record
            .command
            .as_deref()
            .filter(|_| record.outcome.status == i32::from(wire::command_outcome::Status::Accepted))
            .and_then(rerun_parts)
            .is_some_and(|(newer, _)| {
                newer.fragment_id.is_empty() || newer.fragment_id == state.fragment_id
            });
        if !follows {
            return Ok(None);
        }
        self.pending.pop_front();
        record.executing = true;
        record.updated = now;
        let newer = record.command.take().map(|command| *command);
        self.finish(
            &current.client_instance_id,
            current.seq,
            wire::command_outcome::Status::Superseded,
            "",
            now,
        )?;
        Ok(newer)
    }

    /// Whether the next command is a rerun of the whole app: as in
    /// Streamlit, it stops the run in progress, which ends early for it,
    /// rather than waiting for that run to end. A fragment's rerun waits for
    /// its turn, as there, and so does a command behind another (S-19).
    #[must_use]
    pub fn next_is_app_rerun(&self) -> bool {
        self.pending
            .iter()
            .filter_map(|(id, seq)| self.clients.get(id)?.records.get(seq))
            .find(|r| r.outcome.status == i32::from(wire::command_outcome::Status::Accepted))
            .and_then(|r| r.command.as_deref())
            .is_some_and(|c| match &c.request {
                Some(wire::command::Request::Rerun(state)) => state.fragment_id.is_empty(),
                Some(wire::command::Request::WidgetPatch(patch)) => patch
                    .state
                    .as_ref()
                    .is_none_or(|state| state.fragment_id.is_empty()),
                _ => false,
            })
    }

    /// Stop is a control operation: waiting behind the run it must stop would
    /// deadlock a long-running script. It does not reorder two user events.
    pub fn take_stop(&mut self, now: u64) -> Option<wire::Command> {
        let index = self.pending.iter().position(|(id, seq)| {
            self.clients
                .get(id)
                .and_then(|c| c.records.get(seq))
                .and_then(|r| r.command.as_deref())
                .is_some_and(|c| matches!(c.request, Some(wire::command::Request::Stop(_))))
        })?;
        let (id, seq) = self.pending.remove(index)?;
        let record = self.clients.get_mut(&id)?.records.get_mut(&seq)?;
        record.executing = true;
        record.updated = now;
        record.command.take().map(|command| *command)
    }

    /// Give an admitted command its terminal outcome; a command that has one
    /// already keeps it.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for an `Accepted` status or an overlong code,
    /// [`Error::UnknownClient`] for a client or command not known, and
    /// [`Error::RevisionExhausted`] when the delivery sequence runs out.
    pub fn finish(
        &mut self,
        id: &str,
        seq: u64,
        status: wire::command_outcome::Status,
        code: &'static str,
        now: u64,
    ) -> Result<wire::CommandOutcome, Error> {
        if status == wire::command_outcome::Status::Accepted || code.len() > 96 {
            return Err(Error::InvalidMessage);
        }
        let client = self.clients.get_mut(id).ok_or(Error::UnknownClient)?;
        let record = client.records.get_mut(&seq).ok_or(Error::UnknownClient)?;
        if record.outcome.status != i32::from(wire::command_outcome::Status::Accepted) {
            return Ok(record.outcome.clone());
        }
        let delivery_seq = client
            .delivered
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        client.delivered = delivery_seq;
        record.outcome.delivery_seq = delivery_seq;
        record.command = None;
        record.executing = false;
        record.updated = now;
        record.outcome.status = status.into();
        record.outcome.code = code.into();
        // Retain the fingerprint and outcome for retries but release command
        // payload capacity, preserving a fixed terminal-record reservation.
        // A record holds its 256 reserved bytes at least.
        self.bytes = self.bytes.saturating_sub(record.bytes.saturating_sub(256));
        record.bytes = 256;
        self.open = self.open.saturating_sub(1);
        self.open_wire = self
            .open_wire
            .saturating_sub(std::mem::take(&mut record.wire));
        self.pending
            .retain(|(owner, number)| owner != id || *number != seq);
        Ok(record.outcome.clone())
    }

    /// Rejects the widget patch `seq` as stale, and with it the reruns and
    /// patches of the same browser queued behind it: they were sent before
    /// the browser knew, and running them first would reorder its
    /// interactions. Until the browser handled this rejection, those it
    /// sends are rejected as well ([`Commands::behind_stale`]); it then sends
    /// them again, each with its own values, in their order.
    ///
    /// # Errors
    ///
    /// Those of [`Commands::finish`].
    pub fn reject_stale(&mut self, id: &str, seq: u64, now: u64) -> Result<(), Error> {
        let outcome = self.finish(
            id,
            seq,
            wire::command_outcome::Status::Rejected,
            "widget_base_stale",
            now,
        )?;
        let behind: Vec<u64> = self
            .pending
            .iter()
            .filter(|(owner, number)| owner == id && *number > seq)
            .filter(|(_, number)| {
                self.clients
                    .get(id)
                    .and_then(|client| client.records.get(number))
                    .and_then(|record| record.command.as_deref())
                    .is_some_and(|command| rerun_parts(command).is_some())
            })
            .map(|(_, number)| *number)
            .collect();
        if let Some(client) = self.clients.get_mut(id) {
            client.stale = outcome.delivery_seq;
        }
        for number in behind {
            self.finish(
                id,
                number,
                wire::command_outcome::Status::Rejected,
                "behind_stale",
                now,
            )?;
        }
        Ok(())
    }

    /// Whether `command`, just admitted, is a rerun or a patch the browser
    /// sent before it handled a stale rejection: it goes again after it.
    #[must_use]
    pub fn behind_stale(&self, command: &wire::Command) -> bool {
        rerun_parts(command).is_some()
            && self
                .clients
                .get(&command.client_instance_id)
                .is_some_and(|client| client.stale > client.handled)
    }

    /// Records a rejection for a command that was not admitted, such as a
    /// sequence gap: a terminal outcome the browser receives on the outcome
    /// lane, carrying the sequence the server expects. The accepted cursor
    /// does not move, so the expected command is still admitted later.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for an overlong code or a sequence already
    /// accepted or recorded, [`Error::UnknownClient`] for a client not known,
    /// [`Error::ResourceExhausted`] beyond the pending limits, and
    /// [`Error::RevisionExhausted`] when the delivery sequence runs out.
    pub fn reject(
        &mut self,
        id: &str,
        seq: u64,
        code: &'static str,
        now: u64,
    ) -> Result<wire::CommandOutcome, Error> {
        if code.len() > 96 {
            return Err(Error::InvalidMessage);
        }
        let client = self.clients.get_mut(id).ok_or(Error::UnknownClient)?;
        if seq <= client.accepted || client.records.contains_key(&seq) {
            return Err(Error::InvalidMessage);
        }
        if self.count >= self.max_records {
            return Err(Error::ResourceExhausted);
        }
        let delivery_seq = client
            .delivered
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        client.delivered = delivery_seq;
        let outcome = wire::CommandOutcome {
            client_instance_id: id.to_owned(),
            seq,
            status: wire::command_outcome::Status::Rejected.into(),
            code: code.into(),
            expected_seq: client.accepted.checked_add(1).unwrap_or(0),
            delivery_seq,
        };
        client.records.insert(
            seq,
            Record {
                fingerprint: blake3::hash(&[]),
                command: None,
                outcome: outcome.clone(),
                executing: false,
                updated: now,
                bytes: 256,
                wire: 0,
            },
        );
        self.count = self.count.saturating_add(1);
        self.bytes = self.bytes.saturating_add(256);
        Ok(outcome)
    }

    /// The browser handled the outcomes up to `seq`; their records may go.
    ///
    /// # Errors
    ///
    /// [`Error::UnknownClient`] for a client not known, and
    /// [`Error::InvalidAck`] for a sequence behind the handled one or beyond
    /// the delivered one.
    pub fn acknowledge(&mut self, id: &str, seq: u64) -> Result<(), Error> {
        let client = self.clients.get_mut(id).ok_or(Error::UnknownClient)?;
        if seq < client.handled || seq > client.delivered {
            return Err(Error::InvalidAck);
        }
        client.handled = seq;
        self.prune(id, None);
        Ok(())
    }

    fn prune(&mut self, id: &str, before: Option<u64>) {
        let Some(client) = self.clients.get_mut(id) else {
            return;
        };
        client.records.retain(|_, record| {
            let terminal =
                record.outcome.status != i32::from(wire::command_outcome::Status::Accepted);
            let remove = terminal
                && (record.outcome.delivery_seq <= client.handled
                    || before.is_some_and(|time| record.updated <= time));
            if remove {
                self.count = self.count.saturating_sub(1);
                self.bytes = self.bytes.saturating_sub(record.bytes);
            }
            !remove
        });
    }

    /// Expiry never executes an uncertain command again. Registered client
    /// cursors remain, so an expired retry receives an explicit unknown result,
    /// and a browser waiting on an expired outcome learns of it from the
    /// sequences [`Self::retained`] leaves out of its next welcome.
    pub fn expire(&mut self, now: u64) {
        let Some(before) = now.checked_sub(self.retention_ms) else {
            return;
        };
        let ids: Vec<_> = self.clients.keys().cloned().collect();
        for id in ids {
            self.prune(&id, Some(before));
        }
    }

    #[must_use]
    pub fn outcomes(&self) -> Vec<wire::CommandOutcome> {
        let mut outcomes: Vec<_> = self
            .clients
            .values()
            .flat_map(|client| client.records.values().map(|record| record.outcome.clone()))
            .collect();
        outcomes.sort_by(|a, b| {
            (&a.client_instance_id, a.delivery_seq).cmp(&(&b.client_instance_id, b.delivery_seq))
        });
        outcomes
    }

    /// The next outcome for `client` after `after_delivery`, in delivery order.
    #[must_use]
    pub fn next_outcome(&self, client: &str, after_delivery: u64) -> Option<wire::CommandOutcome> {
        self.clients
            .get(client)?
            .records
            .values()
            .filter(|record| record.outcome.delivery_seq > after_delivery)
            .min_by_key(|record| record.outcome.delivery_seq)
            .map(|record| record.outcome.clone())
    }

    #[must_use]
    pub const fn retained_bytes(&self) -> usize {
        self.bytes
    }

    /// Whether `seq` of `id` was admitted and still awaits its dispatch: a
    /// command that will run, holding what it references.
    #[must_use]
    pub fn awaits_dispatch(&self, id: &str, seq: u64) -> bool {
        self.clients
            .get(id)
            .and_then(|client| client.records.get(&seq))
            .is_some_and(|record| {
                record.command.is_some()
                    && record.outcome.status == i32::from(wire::command_outcome::Status::Accepted)
            })
    }

    #[must_use]
    pub fn checkpoint(&self) -> Vec<wire::CommandClient> {
        let mut clients: Vec<_> = self
            .clients
            .iter()
            .map(|(id, client)| wire::CommandClient {
                id: id.clone(),
                accepted: client.accepted,
                handled: client.handled,
                last_delivery: client.delivered,
                records: client
                    .records
                    .values()
                    .map(|record| wire::CommandRecord {
                        fingerprint: record.fingerprint.as_bytes().to_vec().into(),
                        command: record.command.as_deref().cloned(),
                        outcome: Some(record.outcome.clone()),
                        executing: record.executing,
                        updated_ms: record.updated,
                    })
                    .collect(),
            })
            .collect();
        clients.sort_by(|a, b| a.id.cmp(&b.id));
        clients
    }

    /// Process recovery does not reexecute accepted work. A command which had
    /// started can have external side effects without a persisted completion.
    /// An accepted but unstarted command is explicitly cancelled. Retrying the
    /// old ID returns that outcome, even after a fresh runtime has been built.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for a saved client or outcome that is not
    /// consistent, [`Error::ResourceExhausted`] beyond the pending limits, the
    /// errors of [`Self::register`], and [`Error::RevisionExhausted`] when
    /// the delivery sequence runs out.
    pub fn restore(
        clients: Vec<wire::CommandClient>,
        limits: &wire::Limits,
        now: u64,
    ) -> Result<Self, Error> {
        let mut result = Self::new(limits);
        for saved in clients {
            result.register(saved.id.clone())?;
            if saved.handled > saved.last_delivery {
                return Err(Error::InvalidMessage);
            }
            let client = result
                .clients
                .get_mut(&saved.id)
                .ok_or(Error::InvalidMessage)?;
            client.accepted = saved.accepted;
            client.handled = saved.handled;
            client.delivered = saved.last_delivery;
            for record in saved.records {
                let mut outcome = record.outcome.ok_or(Error::InvalidMessage)?;
                #[expect(
                    clippy::map_err_ignore,
                    reason = "errors are bounded codes that carry no data"
                )]
                let fingerprint: [u8; 32] = record
                    .fingerprint
                    .as_ref()
                    .try_into()
                    .map_err(|_| Error::InvalidMessage)?;
                if outcome.client_instance_id != saved.id
                    || outcome.seq == 0
                    || outcome.seq > saved.accepted
                    || outcome.delivery_seq > saved.last_delivery
                    || outcome.delivery_seq == 0
                    || outcome.code.len() > 96
                    || client.records.contains_key(&outcome.seq)
                    || wire::command_outcome::Status::try_from(outcome.status).is_err()
                {
                    return Err(Error::InvalidMessage);
                }
                if result.count >= result.max_records {
                    return Err(Error::ResourceExhausted);
                }
                if outcome.status == i32::from(wire::command_outcome::Status::Accepted) {
                    client.delivered = client
                        .delivered
                        .checked_add(1)
                        .ok_or(Error::RevisionExhausted)?;
                    outcome.delivery_seq = client.delivered;
                    outcome.status = if record.executing {
                        wire::command_outcome::Status::OutcomeUnknown
                    } else {
                        wire::command_outcome::Status::Cancelled
                    }
                    .into();
                    outcome.code = "runtime_lost".into();
                }
                client.records.insert(
                    outcome.seq,
                    Record {
                        fingerprint: blake3::Hash::from_bytes(fingerprint),
                        command: None,
                        outcome,
                        executing: false,
                        updated: now,
                        bytes: 256,
                        wire: 0,
                    },
                );
                result.count = result.count.saturating_add(1);
                result.bytes = result.bytes.saturating_add(256);
            }
        }
        Ok(result)
    }
}

/// A rerun's request and the widget values it sends: all of them, or the
/// changes of a widget patch.
fn rerun_parts(
    command: &wire::Command,
) -> Option<(&blitnoi_proto::ClientState, &[blitnoi_proto::WidgetState])> {
    match command.request.as_ref()? {
        wire::command::Request::Rerun(state) => Some((
            state,
            state
                .widget_states
                .as_ref()
                .map_or(&[][..], |states| states.widgets.as_slice()),
        )),
        wire::command::Request::WidgetPatch(patch) => {
            Some((patch.state.as_ref()?, patch.changes.as_slice()))
        }
        wire::command::Request::Stop(_)
        | wire::command::Request::ClearCache(_)
        | wire::command::Request::RunOnSave(_)
        | wire::command::Request::FileUrls(_)
        | wire::command::Request::BackendOperation(_)
        | wire::command::Request::GitInfo(_)
        | wire::command::Request::DebugDisconnect(_) => None,
    }
}

/// A BLAKE3 hash in lowercase hexadecimal, as content is named.
fn is_hash(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// A widget value that is an event of this rerun only: a click, a
/// submission, a chat entry or a component's trigger.
pub const fn is_event(state: &blitnoi_proto::WidgetState) -> bool {
    use blitnoi_proto::widget_state::Value;
    match &state.value {
        Some(Value::TriggerValue(value)) => *value,
        Some(
            Value::StringTriggerValue(_) | Value::ChatInputValue(_) | Value::JsonTriggerValue(_),
        ) => true,
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use blitnoi_proto::{ClientState, WidgetState, WidgetStates, widget_state};

    fn value_only(id: &str, seq: u64, value: i64, fragment: &str) -> wire::Command {
        wire::Command {
            client_instance_id: id.into(),
            seq,
            client_storage: None,
            values: Vec::new(),
            request: Some(wire::command::Request::Rerun(ClientState {
                widget_states: Some(WidgetStates {
                    widgets: vec![WidgetState {
                        id: "number".into(),
                        value: Some(widget_state::Value::IntValue(value)),
                    }],
                }),
                fragment_id: fragment.into(),
                ..Default::default()
            })),
        }
    }

    #[test]
    fn value_only_reruns_waiting_in_a_row_run_once_with_the_last_values() {
        let mut queue = Commands::new(&crate::default_limits());
        queue.register("tab".into()).unwrap();
        for seq in 1..=4 {
            queue
                .admit(value_only("tab", seq, i64::try_from(seq).unwrap(), ""), 0)
                .unwrap();
        }
        let mut running = queue.next_command(1).unwrap();
        while let Some(newer) = queue.supersede(&running, 1).unwrap() {
            running = newer;
        }
        assert_eq!(running, value_only("tab", 4, 4, ""));
        for seq in 1..=3 {
            let Admission::Duplicate(outcome) = queue
                .admit(value_only("tab", seq, i64::try_from(seq).unwrap(), ""), 2)
                .unwrap()
            else {
                panic!("not recorded");
            };
            assert_eq!(
                outcome.status,
                i32::from(wire::command_outcome::Status::Superseded)
            );
        }
        // An event is a barrier, and a fragment's rerun does not replace the
        // whole app's.
        queue
            .finish("tab", 4, wire::command_outcome::Status::Completed, "", 3)
            .unwrap();
        queue.admit(command("tab", 5, "Alice"), 4).unwrap();
        queue.admit(value_only("tab", 6, 6, ""), 4).unwrap();
        let event = queue.next_command(5).unwrap();
        assert!(queue.supersede(&event, 5).unwrap().is_none());
        queue
            .finish("tab", 5, wire::command_outcome::Status::Completed, "", 6)
            .unwrap();
        queue.admit(value_only("tab", 7, 7, "fragment"), 6).unwrap();
        let whole = queue.next_command(7).unwrap();
        assert!(queue.supersede(&whole, 7).unwrap().is_none());
    }

    fn command(id: &str, seq: u64, value: &str) -> wire::Command {
        wire::Command {
            client_instance_id: id.into(),
            seq,
            client_storage: None,
            values: Vec::new(),
            request: Some(wire::command::Request::Rerun(ClientState {
                widget_states: Some(WidgetStates {
                    widgets: vec![
                        WidgetState {
                            id: "name".into(),
                            value: Some(widget_state::Value::StringValue(value.into())),
                        },
                        WidgetState {
                            id: "submit".into(),
                            value: Some(widget_state::Value::TriggerValue(true)),
                        },
                    ],
                }),
                ..Default::default()
            })),
        }
    }

    #[test]
    fn retries_do_not_repeat_events_or_replace_captured_values() {
        let mut queue = Commands::new(&crate::default_limits());
        queue.register("tab".into()).unwrap();
        let alice = command("tab", 1, "Alice");
        assert!(matches!(
            queue.admit(alice.clone(), 0).unwrap(),
            Admission::New(_)
        ));
        assert!(matches!(
            queue.admit(alice.clone(), 1).unwrap(),
            Admission::Duplicate(_)
        ));
        assert_eq!(
            queue.admit(command("tab", 1, "Bob"), 2),
            Err(Error::ConflictingCommand)
        );
        let bob = command("tab", 2, "Bob");
        queue.admit(bob.clone(), 3).unwrap();
        assert_eq!(queue.next_command(4), Some(alice));
        queue
            .finish("tab", 1, wire::command_outcome::Status::Completed, "", 5)
            .unwrap();
        assert_eq!(queue.next_command(6), Some(bob));
        assert!(queue.next_command(7).is_none());
    }

    #[test]
    fn a_stale_patch_rejects_the_reruns_sent_before_the_browser_knew() {
        // Submit Alice as a patch the server finds stale, then Bob: Bob must
        // not run first, nor Alice's submission go again with Bob's values.
        let mut queue = Commands::new(&crate::default_limits());
        queue.register("tab".into()).unwrap();
        queue.admit(command("tab", 1, "Alice"), 0).unwrap();
        queue.admit(command("tab", 2, "Bob"), 0).unwrap();
        let stop = wire::Command {
            client_instance_id: "tab".into(),
            seq: 3,
            request: Some(wire::command::Request::Stop(true)),
            ..Default::default()
        };
        queue.admit(stop.clone(), 0).unwrap();
        assert_eq!(queue.next_command(1).unwrap().seq, 1);
        queue.reject_stale("tab", 1, 1).unwrap();
        let Admission::Duplicate(bob) = queue.admit(command("tab", 2, "Bob"), 2).unwrap() else {
            panic!("recorded");
        };
        assert_eq!(bob.code, "behind_stale");
        // A command that is not a rerun keeps its place.
        assert_eq!(queue.next_command(2), Some(stop));
        // A rerun sent before the browser handled the rejection goes again too.
        let late = command("tab", 4, "Carol");
        assert!(queue.behind_stale(&late));
        // Once handled, the browser's resent commands run, in its order.
        queue.acknowledge("tab", bob.delivery_seq).unwrap();
        assert!(!queue.behind_stale(&late));
    }

    #[test]
    fn reload_incarnations_and_expired_retries_do_not_reuse_sequence_numbers() {
        let mut queue = Commands::new(&crate::default_limits());
        queue.register("old".into()).unwrap();
        queue.admit(command("old", 1, "A"), 0).unwrap();
        assert_eq!(
            queue.admit(command("old", 3, "A"), 0),
            Err(Error::SequenceGap)
        );
        queue.acknowledge("old", 1).unwrap();
        assert!(matches!(
            queue.admit(command("old", 1, "A"), 0).unwrap(),
            Admission::Duplicate(_)
        ));
        queue
            .finish("old", 1, wire::command_outcome::Status::Completed, "", 1)
            .unwrap();
        queue.acknowledge("old", 2).unwrap();
        assert_eq!(
            queue.admit(command("old", 1, "A"), 2),
            Err(Error::UnknownClient)
        );
        queue.register("new".into()).unwrap();
        assert!(matches!(
            queue.admit(command("new", 1, "B"), 3).unwrap(),
            Admission::New(_)
        ));
    }

    #[test]
    fn retained_sequences_leave_out_results_expiry_removed_before_delivery() {
        let limits = crate::default_limits();
        let retention = u64::from(limits.outcome_age_ms);
        let mut queue = Commands::new(&limits);
        queue.register("tab".into()).unwrap();
        queue.admit(command("tab", 1, "A"), 0).unwrap();
        queue.admit(command("tab", 2, "B"), 0).unwrap();
        queue.next_command(1).unwrap();
        queue
            .finish("tab", 1, wire::command_outcome::Status::Completed, "", 1)
            .unwrap();
        // A gap rejection is not an accepted sequence.
        assert_eq!(
            queue.admit(command("tab", 4, "D"), 2),
            Err(Error::SequenceGap)
        );
        queue.reject("tab", 4, "sequence_gap", 2).unwrap();
        assert_eq!(queue.retained("tab"), vec![1, 2]);
        // The completed result expires unacknowledged; the cursor stays and
        // the running command is never pruned.
        queue.expire(retention + 1);
        assert_eq!(queue.accepted("tab"), Some(2));
        assert_eq!(queue.retained("tab"), vec![2]);
        assert_eq!(queue.retained("other"), Vec::<u64>::new());
    }

    #[test]
    fn a_command_beyond_the_pending_limits_fails_alone() {
        let limits = wire::Limits {
            pending_commands: 1,
            ..crate::default_limits()
        };
        let mut queue = Commands::new(&limits);
        queue.register("tab".into()).unwrap();
        queue.admit(command("tab", 1, "A"), 0).unwrap();
        let Admission::New(refused) = queue.admit(command("tab", 2, "B"), 0).unwrap() else {
            panic!("a refusal is the command's outcome")
        };
        assert_eq!(
            refused.status,
            i32::from(wire::command_outcome::Status::Rejected)
        );
        assert_eq!(refused.code, "resource_exhausted");
        // Its sequence is taken: the next command follows without a gap, and
        // a retry gets the same refusal.
        assert_eq!(queue.accepted("tab"), Some(2));
        assert_eq!(
            queue.admit(command("tab", 2, "B"), 0),
            Ok(Admission::Duplicate(refused))
        );
        assert_eq!(queue.next_command(1).unwrap().seq, 1);
        assert!(
            queue.next_command(1).is_none(),
            "the refused command never runs"
        );
        queue
            .finish("tab", 1, wire::command_outcome::Status::Completed, "", 1)
            .unwrap();
        // A finished command no longer counts against the pending limits,
        // as the browser no longer counts it once it has its outcome.
        let Admission::New(accepted) = queue.admit(command("tab", 3, "C"), 2).unwrap() else {
            panic!("admitted")
        };
        assert_eq!(
            accepted.status,
            i32::from(wire::command_outcome::Status::Accepted)
        );
        // Finished records the browser never acknowledges are bounded: four
        // times the pending count, beyond which the browser broke its limits.
        queue
            .finish("tab", 3, wire::command_outcome::Status::Completed, "", 3)
            .unwrap();
        queue.admit(command("tab", 4, "D"), 4).unwrap();
        let last = queue
            .finish("tab", 4, wire::command_outcome::Status::Completed, "", 4)
            .unwrap();
        assert_eq!(
            queue.admit(command("tab", 5, "E"), 5),
            Err(Error::ResourceExhausted)
        );
        queue.acknowledge("tab", last.delivery_seq).unwrap();
        assert_eq!(queue.retained_bytes(), 0);
        queue.admit(command("tab", 5, "E"), 5).unwrap();
    }

    #[test]
    fn the_pending_bytes_are_those_the_browser_counts_the_encoded_command() {
        let limits = wire::Limits {
            pending_command_bytes: 64 * 1024,
            ..crate::default_limits()
        };
        let mut queue = Commands::new(&limits);
        queue.register("tab".into()).unwrap();
        // Many small widgets: decoded, they take far more than encoded, and
        // the memory accounting counts that; the limit does not.
        let widgets: Vec<WidgetState> = (0..300)
            .map(|index| WidgetState {
                id: format!("widget-{index:04}-{}", "x".repeat(40)),
                value: Some(widget_state::Value::IntValue(index)),
            })
            .collect();
        let rerun = wire::Command {
            client_instance_id: "tab".into(),
            seq: 1,
            client_storage: None,
            values: Vec::new(),
            request: Some(wire::command::Request::Rerun(ClientState {
                widget_states: Some(WidgetStates { widgets }),
                ..Default::default()
            })),
        };
        let wire_bytes = Commands::wire_bytes(&rerun);
        assert!(wire_bytes < 64 * 1024);
        assert!(Commands::admission_bytes(&rerun).unwrap() > 64 * 1024);
        let Admission::New(outcome) = queue.admit(rerun, 0).unwrap() else {
            panic!("admitted")
        };
        assert_eq!(
            outcome.status,
            i32::from(wire::command_outcome::Status::Accepted)
        );
        assert!(queue.retained_bytes() > 64 * 1024);
        // Up to the limit, by the encoded length.
        let mut large = command("tab", 2, &"y".repeat(64 * 1024 - wire_bytes - 64));
        large.client_instance_id = "tab".into();
        assert!(Commands::wire_bytes(&large) + wire_bytes <= 64 * 1024);
        let Admission::New(second) = queue.admit(large, 0).unwrap() else {
            panic!("admitted")
        };
        assert_eq!(
            second.status,
            i32::from(wire::command_outcome::Status::Accepted)
        );
        let Admission::New(third) = queue.admit(command("tab", 3, "z"), 0).unwrap() else {
            panic!("refused")
        };
        assert_eq!(third.code, "resource_exhausted");
    }

    fn reference(widget: &str, event: bool) -> wire::ValueReference {
        wire::ValueReference {
            widget_id: widget.into(),
            hash: "0123456789abcdef".repeat(4),
            size: 3_000_000,
            event,
        }
    }

    #[test]
    fn value_references_name_widgets_the_rerun_does_not_carry() {
        let mut rerun = command("tab", 1, "A");
        rerun.values = vec![reference("flow", false)];
        Commands::admission_bytes(&rerun).unwrap();
        for invalid in [
            // Inline too.
            reference("name", false),
            wire::ValueReference {
                hash: "0123456789ABCDEF".repeat(4),
                ..reference("flow", false)
            },
            wire::ValueReference {
                size: 0,
                ..reference("flow", false)
            },
            reference("", false),
        ] {
            let mut wrong = command("tab", 1, "A");
            wrong.values = vec![invalid];
            assert_eq!(
                Commands::admission_bytes(&wrong),
                Err(Error::InvalidMessage)
            );
        }
        let mut twice = command("tab", 1, "A");
        twice.values = vec![reference("flow", false), reference("flow", false)];
        assert_eq!(
            Commands::admission_bytes(&twice),
            Err(Error::InvalidMessage)
        );
        let stop = wire::Command {
            request: Some(wire::command::Request::Stop(true)),
            values: vec![reference("flow", false)],
            ..command("tab", 1, "A")
        };
        assert_eq!(Commands::admission_bytes(&stop), Err(Error::InvalidMessage));
    }

    #[test]
    fn a_value_sent_apart_that_is_an_event_is_a_barrier() {
        for (event, superseded) in [(false, true), (true, false)] {
            let mut queue = Commands::new(&crate::default_limits());
            queue.register("tab".into()).unwrap();
            let mut first = value_only("tab", 1, 1, "");
            first.values = vec![reference("flow", event)];
            queue.admit(first, 0).unwrap();
            queue.admit(value_only("tab", 2, 2, ""), 0).unwrap();
            let current = queue.next_command(1).unwrap();
            assert_eq!(
                queue.supersede(&current, 1).unwrap().is_some(),
                superseded,
                "event: {event}"
            );
        }
    }

    #[test]
    fn cancellation_before_dispatch_does_not_accumulate_queue_entries() {
        let mut queue = Commands::new(&crate::default_limits());
        queue.register("tab".into()).unwrap();
        for seq in 1..1000 {
            queue.admit(command("tab", seq, "A"), seq).unwrap();
            queue
                .finish(
                    "tab",
                    seq,
                    wire::command_outcome::Status::Cancelled,
                    "",
                    seq,
                )
                .unwrap();
            queue.acknowledge("tab", seq * 2).unwrap();
            assert_eq!(queue.pending, VecDeque::new());
            assert_eq!(queue.retained_bytes(), 0);
        }
    }

    #[test]
    fn process_loss_never_reexecutes_an_uncertain_external_effect() {
        let limits = crate::default_limits();
        let mut queue = Commands::new(&limits);
        queue.register("tab".into()).unwrap();
        let first = command("tab", 1, "A");
        let second = command("tab", 2, "B");
        queue.admit(first.clone(), 0).unwrap();
        queue.admit(second.clone(), 0).unwrap();
        queue.next_command(1).unwrap();
        let mut restored = Commands::restore(queue.checkpoint(), &limits, 2).unwrap();
        assert!(restored.next_command(3).is_none());
        let Admission::Duplicate(unknown) = restored.admit(first, 3).unwrap() else {
            panic!("duplicate");
        };
        assert_eq!(
            unknown.status,
            i32::from(wire::command_outcome::Status::OutcomeUnknown)
        );
        let Admission::Duplicate(cancelled) = restored.admit(second, 3).unwrap() else {
            panic!("duplicate");
        };
        assert_eq!(
            cancelled.status,
            i32::from(wire::command_outcome::Status::Cancelled)
        );
        restored.admit(command("tab", 3, "new click"), 4).unwrap();
        assert_eq!(restored.next_command(4).unwrap().seq, 3);
    }
}

#[cfg(test)]
mod state_machine_tests {
    //! A deterministic state-machine test over admission, execution, terminal
    //! outcomes, acknowledgement and expiry (section 9): bounded resources,
    //! monotonically advancing cursors, and retries that are duplicates or
    //! explicit failures, never a second execution.
    use super::*;
    use blitnoi_proto::{ClientState, WidgetState, WidgetStates, widget_state};

    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0
        }
        fn below(&mut self, n: u64) -> u64 {
            self.next().checked_rem(n).expect("a bound above zero")
        }
    }

    fn rerun(client: &str, seq: u64, value: i64) -> wire::Command {
        wire::Command {
            client_instance_id: client.into(),
            seq,
            request: Some(wire::command::Request::Rerun(ClientState {
                widget_states: Some(WidgetStates {
                    widgets: vec![WidgetState {
                        id: "w".into(),
                        value: Some(widget_state::Value::IntValue(value)),
                    }],
                }),
                ..Default::default()
            })),
            ..Default::default()
        }
    }

    #[test]
    #[expect(
        clippy::too_many_lines,
        reason = "the random walk and its invariants, read whole"
    )]
    fn cursors_advance_resources_stay_bounded_and_retries_never_execute_twice() {
        for seed in 1..=8_u64 {
            let mut rng = Rng(seed.wrapping_mul(0x9E37_79B9_7F4A_7C15));
            let mut limits = crate::default_limits();
            limits.pending_commands = 6;
            limits.pending_command_bytes = 8 * 1024;
            limits.outcome_age_ms = 500;
            let mut commands = Commands::new(&limits);
            let clients = ["a", "b"];
            for client in clients {
                commands.register(client.into()).unwrap();
            }
            let mut next_seq = [1_u64, 1];
            let mut executions = 0_usize;
            let mut admitted = 0_usize;
            let mut delivered = [0_u64, 0];
            let mut rejected: [std::collections::BTreeSet<u64>; 2] = Default::default();
            let mut now = 0_u64;
            for step in 0..400 {
                now += rng.below(40);
                let which = usize::try_from(rng.below(2)).unwrap();
                let client = clients[which];
                match rng.below(10) {
                    0..=3 => {
                        // A new command, or a retry of the last one with the
                        // same or different content.
                        let seq = next_seq[which];
                        let retry = seq > 1 && rng.below(3) == 0;
                        let (seq, value) = if retry {
                            (seq - 1, if rng.below(2) == 0 { 1 } else { 2 })
                        } else {
                            (seq, 1)
                        };
                        match commands.admit(rerun(client, seq, value), now) {
                            Ok(Admission::New(outcome)) => {
                                assert!(!retry, "step {step}: a retry is never new");
                                assert_eq!(outcome.seq, seq);
                                assert!(outcome.delivery_seq > delivered[which]);
                                delivered[which] = outcome.delivery_seq;
                                next_seq[which] += 1;
                                admitted += 1;
                            }
                            Ok(Admission::Duplicate(outcome)) => {
                                assert!(
                                    retry && value == 1,
                                    "step {step}: duplicate only for the same bytes"
                                );
                                assert_eq!(outcome.seq, seq);
                            }
                            Err(Error::ConflictingCommand) => {
                                assert!(retry && value == 2, "step {step}");
                            }
                            Err(Error::ResourceExhausted) => {
                                assert!(!retry, "step {step}: a retry needs no capacity");
                            }
                            Err(Error::UnknownClient) => {
                                // A retry of a record expiry pruned: an
                                // explicit unknown result, not an execution.
                                assert!(retry, "step {step}");
                            }
                            Err(error) => panic!("step {step}: {error:?}"),
                        }
                    }
                    4..=6 => {
                        if let Some(command) = commands.next_command(now) {
                            executions += 1;
                            let status = if rng.below(4) == 0 {
                                wire::command_outcome::Status::Cancelled
                            } else {
                                wire::command_outcome::Status::Completed
                            };
                            let outcome = commands
                                .finish(&command.client_instance_id, command.seq, status, "", now)
                                .unwrap();
                            let index = clients
                                .iter()
                                .position(|c| *c == command.client_instance_id)
                                .unwrap();
                            assert!(outcome.delivery_seq > delivered[index]);
                            delivered[index] = outcome.delivery_seq;
                        }
                    }
                    7 => {
                        // The browser acknowledges some delivered outcomes.
                        let handled = commands.handled(client).unwrap();
                        let upto = handled + rng.below(delivered[which] - handled + 1);
                        commands.acknowledge(client, upto).unwrap();
                        assert_eq!(commands.handled(client), Some(upto));
                        // Beyond what was delivered: refused.
                        assert!(matches!(
                            commands.acknowledge(client, delivered[which] + 1),
                            Err(Error::InvalidAck)
                        ));
                    }
                    8 => {
                        let seq = next_seq[which] + 1 + rng.below(3);
                        assert!(matches!(
                            commands.admit(rerun(client, seq, 1), now),
                            Err(Error::SequenceGap)
                        ));
                        // The rejection record needs capacity too: at the
                        // limit it is refused, and the connection ends. A
                        // sequence rejected once is not rejected again.
                        match commands.reject(client, seq, "sequence_gap", now) {
                            Ok(outcome) => {
                                // Rejected again only once the record expired.
                                rejected[which].insert(seq);
                                assert_eq!(outcome.expected_seq, next_seq[which]);
                                assert!(outcome.delivery_seq > delivered[which]);
                                delivered[which] = outcome.delivery_seq;
                            }
                            Err(Error::ResourceExhausted) => {}
                            Err(Error::InvalidMessage) => {
                                assert!(rejected[which].contains(&seq), "step {step}");
                            }
                            Err(error) => panic!("step {step}: {error:?}"),
                        }
                    }
                    _ => commands.expire(now),
                }
                // Invariants after every step: bounded bytes, and the count
                // and bytes the log accounts are those of its records.
                assert!(
                    commands.retained_bytes()
                        <= usize::try_from(limits.pending_command_bytes).unwrap()
                );
                let records: usize = commands.clients.values().map(|c| c.records.len()).sum();
                let bytes: usize = commands
                    .clients
                    .values()
                    .flat_map(|c| c.records.values())
                    .map(|r| r.bytes)
                    .sum();
                assert_eq!(records, commands.count, "step {step}");
                assert_eq!(bytes, commands.bytes, "step {step}");
                for (index, name) in clients.iter().enumerate() {
                    let accepted = commands.accepted(name).unwrap();
                    assert_eq!(
                        accepted + 1,
                        next_seq[index],
                        "accepted cursor follows admission"
                    );
                    assert!(commands.handled(name).unwrap() <= delivered[index]);
                }
                let outcomes = commands.outcomes();
                for pair in outcomes.windows(2) {
                    if let [first, second] = pair
                        && first.client_instance_id == second.client_instance_id
                    {
                        assert!(first.delivery_seq < second.delivery_seq);
                    }
                }
                for outcome in &outcomes {
                    let index = clients
                        .iter()
                        .position(|c| *c == outcome.client_instance_id)
                        .unwrap();
                    assert!(outcome.delivery_seq <= delivered[index]);
                }
            }
            assert!(
                executions <= admitted,
                "seed {seed}: every execution was admitted once"
            );
            assert!(
                admitted > 20,
                "seed {seed}: the run exercised admission ({admitted})"
            );
        }
    }
}
