// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! A worker-local peer using the same state, command and credit machinery as
//! the server. No sockets, clock, threads or random-number generator are needed.
use std::sync::Arc;

use blitnoi_proto::{BackMsg, ForwardMsg, back_msg};
use bytes::Bytes;
use prost::Message as _;

use crate::{
    Commands, ContentStore, Error, Flow, ReplicatedSession, SnapshotTransfer, to_u64, to_usize,
    wire,
};

#[derive(Debug)]
pub struct LocalSession {
    tree: ReplicatedSession,
    commands: Commands,
    limits: wire::Limits,
    id: String,
    client: String,
    tab: String,
    generation: u64,
    flow: Flow,
    welcome: Option<wire::Welcome>,
    heartbeat: bool,
    snapshot: Option<SnapshotTransfer>,
    snapshot_id: u64,
    snapshot_required: bool,
    controls: Vec<(bool, u64, usize)>,
    control_bytes: usize,
    effect_sent: u64,
    outcome_sent: u64,
    active: Option<u64>,
}

impl LocalSession {
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] for an empty or overlong ID, and
    /// [`Error::ResourceExhausted`] for limits a session cannot start in.
    pub fn new(id: String, mut limits: wire::Limits) -> Result<Self, Error> {
        if id.is_empty() || id.len() > 64 {
            return Err(Error::InvalidMessage);
        }
        // Local content has no HTTP lifetime or authority. It travels inline,
        // through the bounded staged-snapshot path when larger than a frame.
        #[expect(
            clippy::map_err_ignore,
            reason = "errors are bounded codes that carry no data"
        )]
        let inline_bytes =
            u32::try_from(limits.snapshot_bytes).map_err(|_| Error::ResourceExhausted)?;
        limits.inline_bytes = inline_bytes;
        let tree = ReplicatedSession::new(
            id.clone(),
            limits,
            Arc::new(ContentStore::new(
                usize::try_from(limits.state_bytes).unwrap_or(usize::MAX),
                to_usize(limits.max_nodes),
            )),
        )?;
        let client = format!("{id}:client");
        let mut commands = Commands::new(&limits);
        commands.register(client.clone())?;
        let flow = Flow::new(
            tree.revision(),
            0,
            usize::try_from(limits.credit_bytes).unwrap_or(usize::MAX),
        );
        Ok(Self {
            tree,
            commands,
            limits,
            id,
            client,
            tab: String::new(),
            generation: 0,
            flow,
            welcome: None,
            heartbeat: false,
            snapshot: None,
            snapshot_id: 0,
            snapshot_required: false,
            controls: Vec::new(),
            control_bytes: 0,
            effect_sent: 0,
            outcome_sent: 0,
            active: None,
        })
    }

    /// Take a frame from the browser.
    ///
    /// # Errors
    ///
    /// The refusal that ends the connection: a frame of another generation,
    /// an invalid acknowledgement or command, and the like.
    pub fn receive(&mut self, frame: wire::ClientFrame, now: u64) -> Result<(), Error> {
        if let Some(wire::client_frame::Message::Hello(hello)) = frame.message {
            if frame.connection_generation != 0 {
                return Err(Error::StaleConnection);
            }
            return self.open(hello);
        }
        if self.generation == 0 || frame.connection_generation != self.generation {
            return Err(Error::StaleConnection);
        }
        match frame.message.ok_or(Error::InvalidMessage)? {
            wire::client_frame::Message::Ack(ack) => {
                let revision = ack.applied.ok_or(Error::InvalidAck)?;
                // Check all control cursors before releasing any lane.
                if ack.handled_effect < self.tree.handled_effect()
                    || ack.handled_effect > self.effect_sent
                    || ack.handled_outcome
                        < self
                            .commands
                            .handled(&self.client)
                            .ok_or(Error::UnknownClient)?
                    || ack.handled_outcome > self.outcome_sent
                {
                    return Err(Error::InvalidAck);
                }
                if let Some(snapshot) = self
                    .snapshot
                    .as_ref()
                    .filter(|s| s.begin.revision.as_ref() == Some(&revision))
                {
                    if !snapshot.complete() {
                        return Err(Error::InvalidAck);
                    }
                    self.flow.snapshot_applied(&revision)?;
                    self.tree.release_log_through(&revision);
                    self.snapshot = None;
                    self.snapshot_required = false;
                } else {
                    self.flow.acknowledge(self.generation, &revision)?;
                    self.tree.release_log_through(&revision);
                }
                self.tree.acknowledge_effects(ack.handled_effect)?;
                self.commands
                    .acknowledge(&self.client, ack.handled_outcome)?;
                self.controls.retain(|&(effect, seq, bytes)| {
                    let handled = if effect {
                        ack.handled_effect
                    } else {
                        ack.handled_outcome
                    };
                    if seq <= handled {
                        self.control_bytes = self.control_bytes.saturating_sub(bytes);
                        false
                    } else {
                        true
                    }
                });
            }
            wire::client_frame::Message::SnapshotAck(ack) => {
                self.snapshot
                    .as_mut()
                    .ok_or(Error::InvalidAck)?
                    .acknowledge(&ack)?;
            }
            wire::client_frame::Message::Command(command) => {
                if command.client_instance_id != self.client {
                    return Err(Error::UnknownClient);
                }
                self.commands.expire(now);
                self.commands.admit(command, now)?;
            }
            wire::client_frame::Message::Heartbeat(_) => self.heartbeat = true,
            wire::client_frame::Message::Resynchronize(_) => {
                self.flow = Flow::new(
                    wire::Revision {
                        epoch: self.id.clone(),
                        version: 0,
                    },
                    self.generation,
                    usize::try_from(self.limits.credit_bytes).unwrap_or(usize::MAX),
                );
                self.snapshot = None;
                self.snapshot_required = true;
            }
            wire::client_frame::Message::Hello(_) => return Err(Error::InvalidMessage),
        }
        Ok(())
    }

    fn open(&mut self, hello: wire::Hello) -> Result<(), Error> {
        if !hello.versions.contains(&1) || hello.tab_id.is_empty() || hello.tab_id.len() > 128 {
            return Err(Error::InvalidMessage);
        }
        if !self.tab.is_empty() && self.tab != hello.tab_id {
            return Err(Error::UnknownClient);
        }
        let recovered = !hello.session_id.is_empty() && hello.session_id != self.id;
        if !recovered
            && !hello.client_instance_id.is_empty()
            && hello.client_instance_id != self.client
        {
            return Err(Error::UnknownClient);
        }
        let mut limits = self.limits;
        if let Some(requested) = hello.limits {
            if requested.credit_bytes != 0 {
                limits.credit_bytes = limits.credit_bytes.min(requested.credit_bytes);
            }
            if requested.frame_bytes != 0 {
                limits.frame_bytes = limits.frame_bytes.min(requested.frame_bytes);
            }
            if requested.snapshot_bytes != 0 {
                limits.snapshot_bytes = limits.snapshot_bytes.min(requested.snapshot_bytes);
            }
        }
        if limits.credit_bytes < 16 * 1024
            || limits.frame_bytes < 1024
            || u64::from(limits.frame_bytes) > limits.credit_bytes
        {
            return Err(Error::InvalidMessage);
        }
        self.limits = limits;
        self.tab = hello.tab_id;
        self.generation = self
            .generation
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        self.tree.seal();
        let current = self.tree.revision();
        let applied = hello
            .applied
            .filter(|r| r.epoch == current.epoch && r.version <= current.version);
        self.snapshot_required = applied.is_none() && current.version != 0;
        self.flow = Flow::new(
            applied.unwrap_or_else(|| wire::Revision {
                epoch: self.id.clone(),
                version: 0,
            }),
            self.generation,
            usize::try_from(limits.credit_bytes).unwrap_or(usize::MAX),
        );
        self.snapshot = None;
        self.controls.clear();
        self.control_bytes = 0;
        self.effect_sent = self.tree.handled_effect();
        self.outcome_sent = self
            .commands
            .handled(&self.client)
            .ok_or(Error::UnknownClient)?;
        self.welcome = Some(wire::Welcome {
            protocol_version: 1,
            capabilities: vec!["byte_credit".into(), "snapshot_staging".into()],
            session_id: self.id.clone(),
            client_instance_id: self.client.clone(),
            connection_generation: self.generation,
            current: Some(current),
            accepted_seq: self.commands.accepted(&self.client).unwrap_or(0),
            retained_seqs: self.commands.retained(&self.client),
            limits: Some(limits),
            runtime_ready: self.tree.runtime_ready(),
            handled_effect: self.effect_sent,
            handled_outcome: self.outcome_sent,
            recovered,
            ..Default::default()
        });
        Ok(())
    }

    /// A command is executed once, in admission order, outside this core.
    ///
    /// # Errors
    ///
    /// When the command's widget states cannot be set, or a command this
    /// peer does not run cannot be rejected.
    pub fn next_request(&mut self, now: u64) -> Result<Option<BackMsg>, Error> {
        if self.active.is_some() {
            return Ok(None);
        }
        let Some(command) = self.commands.next_command(now) else {
            return Ok(None);
        };
        self.active = Some(command.seq);
        let request = match command.request {
            Some(wire::command::Request::Rerun(value)) => {
                if let Some(widgets) = &value.widget_states {
                    self.tree.set_widgets(widgets.clone(), now)?;
                }
                Some(back_msg::Type::RerunScript(value))
            }
            Some(wire::command::Request::Stop(value)) => Some(back_msg::Type::StopScript(value)),
            Some(wire::command::Request::RunOnSave(value)) => {
                Some(back_msg::Type::SetRunOnSave(value))
            }
            Some(wire::command::Request::FileUrls(value)) => {
                Some(back_msg::Type::FileUrlsRequest(value))
            }
            Some(wire::command::Request::BackendOperation(value)) => {
                Some(back_msg::Type::BackendOperationRequest(value))
            }
            _ => {
                self.commands.finish(
                    &self.client,
                    command.seq,
                    wire::command_outcome::Status::Rejected,
                    "unsupported_local_command",
                    now,
                )?;
                self.active = None;
                return self.next_request(now);
            }
        };
        Ok(Some(BackMsg {
            r#type: request,
            blitnoi_client_storage: command.client_storage,
        }))
    }

    /// The running command ended.
    ///
    /// # Errors
    ///
    /// [`Error::InvalidMessage`] when no command runs, and the errors of
    /// [`Commands::finish`].
    pub fn finish_request(&mut self, success: bool, now: u64) -> Result<(), Error> {
        let seq = self.active.take().ok_or(Error::InvalidMessage)?;
        let (status, code) = if success {
            (wire::command_outcome::Status::Completed, "")
        } else {
            (
                wire::command_outcome::Status::Rejected,
                "local_execution_failed",
            )
        };
        self.commands.finish(&self.client, seq, status, code, now)?;
        Ok(())
    }

    /// # Errors
    ///
    /// Those of [`ReplicatedSession::ingest`].
    pub fn ingest(&mut self, message: ForwardMsg, now: u64) -> Result<(), Error> {
        self.tree.ingest(message, now)?;
        Ok(())
    }

    fn encode(&self, message: wire::server_frame::Message) -> Bytes {
        wire::ServerFrame {
            connection_generation: self.generation,
            message: Some(message),
        }
        .encode_to_vec()
        .into()
    }

    const fn credit(&self, bytes: usize) -> bool {
        to_u64(
            self.flow
                .outstanding_bytes()
                .saturating_add(self.control_bytes)
                .saturating_add(bytes),
        ) <= self.limits.credit_bytes
            && bytes <= to_usize(self.limits.frame_bytes)
            && self.controls.len() < 4096
    }

    fn control(
        &mut self,
        message: wire::server_frame::Message,
        effect: bool,
        seq: u64,
    ) -> Result<Option<Bytes>, Error> {
        let bytes = self.encode(message);
        if bytes.len() > to_usize(self.limits.frame_bytes) {
            return Err(Error::ResourceExhausted);
        }
        if !self.credit(bytes.len()) {
            return Ok(None);
        }
        self.control_bytes = self.control_bytes.saturating_add(bytes.len());
        self.controls.push((effect, seq, bytes.len()));
        Ok(Some(bytes))
    }

    /// Drain only available byte credit. The worker must not queue another
    /// copy of the whole page while the browser is still applying this window.
    ///
    /// # Errors
    ///
    /// When an update, an effect or a snapshot cannot be made within the
    /// limits, or a sequence runs out.
    pub fn next_frame(&mut self) -> Result<Option<Bytes>, Error> {
        if let Some(welcome) = self.welcome.take() {
            return Ok(Some(
                self.encode(wire::server_frame::Message::Welcome(welcome)),
            ));
        }
        if self.generation == 0 {
            return Ok(None);
        }
        if self.heartbeat {
            self.heartbeat = false;
            return Ok(Some(
                self.encode(wire::server_frame::Message::Heartbeat(true)),
            ));
        }
        if let Some(snapshot) = self.snapshot.as_mut() {
            return Ok(snapshot
                .next_chunk()
                .map(|chunk| self.encode(wire::server_frame::Message::SnapshotChunk(chunk))));
        }
        if let Some(outcome) = self.commands.next_outcome(&self.client, self.outcome_sent) {
            let seq = outcome.delivery_seq;
            if let Some(bytes) =
                self.control(wire::server_frame::Message::Outcome(outcome), false, seq)?
            {
                self.outcome_sent = seq;
                return Ok(Some(bytes));
            }
        }
        let (next_effect, due) = match self.tree.next_effect(self.effect_sent)? {
            Some(effect) => (
                Some(effect.after_version),
                (effect.after_version <= self.flow.sent_version())
                    .then(|| self.tree.outgoing_effect(effect)),
            ),
            None => (None, None),
        };
        if let Some(effect) = due {
            let seq = effect.seq;
            if let Some(bytes) =
                self.control(wire::server_frame::Message::Effect(effect), true, seq)?
            {
                self.effect_sent = seq;
                return Ok(Some(bytes));
            }
        }
        let base = self.flow.sent_revision();
        let through = next_effect.unwrap_or_else(|| self.tree.revision().version);
        if through <= base.version && !self.snapshot_required {
            return Ok(None);
        }
        if !self.snapshot_required
            && let Some(update) = self.tree.compose_batch(
                &base,
                through,
                64,
                to_usize(self.limits.frame_bytes).saturating_sub(64),
            )
        {
            let bytes = self.encode(wire::server_frame::Message::Update(update.clone()));
            if self.credit(bytes.len()) && self.flow.can_send(bytes.len()) {
                self.flow.sent(&update, bytes.len())?;
                return Ok(Some(bytes));
            }
            if bytes.len() <= to_usize(self.limits.frame_bytes) {
                return Ok(None);
            }
        }
        if self.flow.outstanding_bytes() != 0 {
            return Ok(None);
        }
        let available = self
            .limits
            .credit_bytes
            .saturating_sub(to_u64(self.control_bytes))
            // Reserve the bounded SnapshotBegin envelope as well as chunks.
            .saturating_sub(256);
        if available < 1024 {
            return Ok(None);
        }
        self.tree.seal();
        let mut snapshot = self.tree.snapshot().snapshot;
        snapshot.effects.clear();
        snapshot.outcomes.clear();
        self.snapshot_id = self
            .snapshot_id
            .checked_add(1)
            .ok_or(Error::RevisionExhausted)?;
        let transfer = SnapshotTransfer::new(
            self.snapshot_id,
            self.tree.revision(),
            snapshot.encode_to_vec().into(),
            &wire::Limits {
                credit_bytes: available,
                ..self.limits
            },
        )?;
        let begin = transfer.begin.clone();
        self.snapshot = Some(transfer);
        Ok(Some(
            self.encode(wire::server_frame::Message::SnapshotBegin(begin)),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use blitnoi_proto::blitnoi::session::v1::PayloadReference;
    use blitnoi_proto::{
        Delta, Element, ForwardMsgMetadata, Markdown, delta, element, forward_msg,
    };
    use wire::{client_frame::Message as Client, server_frame::Message as Server};

    fn local() -> LocalSession {
        LocalSession::new("worker".into(), crate::default_limits()).unwrap()
    }

    fn hello(peer: &mut LocalSession, applied: Option<wire::Revision>) -> wire::Welcome {
        peer.receive(
            wire::ClientFrame {
                connection_generation: 0,
                message: Some(Client::Hello(wire::Hello {
                    versions: vec![1],
                    tab_id: "tab".into(),
                    applied,
                    ..Default::default()
                })),
            },
            0,
        )
        .unwrap();
        let frame = wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap()).unwrap();
        let Some(Server::Welcome(welcome)) = frame.message else {
            panic!("welcome")
        };
        welcome
    }

    fn receive(peer: &mut LocalSession, message: Client) -> Result<(), Error> {
        peer.receive(
            wire::ClientFrame {
                connection_generation: peer.generation,
                message: Some(message),
            },
            1,
        )
    }

    fn put(peer: &mut LocalSession, text: &str) {
        peer.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    delta_path: vec![0, 0],
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::Delta(Delta {
                    r#type: Some(delta::Type::NewElement(Element {
                        r#type: Some(element::Type::Markdown(Markdown {
                            body: text.into(),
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
    }

    fn command() -> wire::Command {
        wire::Command {
            client_instance_id: "worker:client".into(),
            seq: 1,
            request: Some(wire::command::Request::Rerun(
                blitnoi_proto::ClientState::default(),
            )),
            ..Default::default()
        }
    }

    #[test]
    fn invalid_control_cursors_do_not_release_state_credit() {
        let mut peer = local();
        let welcome = hello(&mut peer, None);
        receive(&mut peer, Client::Command(command())).unwrap();
        peer.next_request(1).unwrap().unwrap();
        peer.finish_request(true, 2).unwrap();
        let frame = wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap()).unwrap();
        let Some(Server::Outcome(outcome)) = frame.message else {
            panic!("outcome")
        };
        let baseline = welcome.current.unwrap();
        receive(
            &mut peer,
            Client::Ack(wire::Ack {
                applied: Some(baseline),
                handled_outcome: outcome.delivery_seq,
                handled_effect: 0,
            }),
        )
        .unwrap();
        peer.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: "run".into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(blitnoi_proto::NewSession {
                    main_script_hash: "main".into(),
                    ..Default::default()
                })),
                ..Default::default()
            },
            3,
        )
        .unwrap();
        put(&mut peer, "new content");
        let next = wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap()).unwrap();
        let Some(Server::Update(update)) = next.message else {
            panic!("update")
        };
        let bytes = peer.flow.outstanding_bytes();
        assert!(bytes > 0);
        assert_eq!(
            receive(
                &mut peer,
                Client::Ack(wire::Ack {
                    applied: update.revision.clone(),
                    handled_outcome: 0,
                    handled_effect: 0,
                })
            ),
            Err(Error::InvalidAck)
        );
        assert_eq!(peer.flow.outstanding_bytes(), bytes);
        // The valid ACK still commits the same state after the rejection.
        receive(
            &mut peer,
            Client::Ack(wire::Ack {
                applied: update.revision,
                handled_outcome: outcome.delivery_seq,
                handled_effect: 0,
            }),
        )
        .unwrap();
        assert_eq!(peer.flow.outstanding_bytes(), 0);
    }

    #[test]
    fn reconnect_replays_the_result_without_reexecuting_a_command() {
        let mut peer = local();
        let first = hello(&mut peer, None);
        receive(&mut peer, Client::Command(command())).unwrap();
        assert!(peer.next_request(1).unwrap().is_some());
        peer.finish_request(true, 2).unwrap();
        let next = hello(&mut peer, first.current);
        assert_eq!(next.accepted_seq, 1);
        assert_eq!(next.connection_generation, 2);
        receive(&mut peer, Client::Command(command())).unwrap();
        assert!(peer.next_request(3).unwrap().is_none());
        let result = wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap()).unwrap();
        let Some(Server::Outcome(outcome)) = result.message else {
            panic!("outcome")
        };
        assert_eq!(
            outcome.status,
            i32::from(wire::command_outcome::Status::Completed)
        );
        assert_eq!(
            peer.receive(
                wire::ClientFrame {
                    connection_generation: 1,
                    message: Some(Client::Command(command())),
                },
                4
            ),
            Err(Error::StaleConnection)
        );
    }

    #[test]
    #[expect(
        clippy::too_many_lines,
        reason = "one scenario, step by step, as the protocol runs it"
    )]
    fn oversized_inline_content_stages_with_bounded_credit_and_no_http_blobs() {
        let mut peer = local();
        hello(&mut peer, None);
        peer.ingest(
            ForwardMsg {
                metadata: Some(ForwardMsgMetadata {
                    run: Some(blitnoi_proto::RunIdentity {
                        script_run_id: "run".into(),
                        ..Default::default()
                    }),
                    ..Default::default()
                }),
                r#type: Some(forward_msg::Type::NewSession(
                    blitnoi_proto::NewSession::default(),
                )),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        let text = "local".repeat(120_000);
        put(&mut peer, &text);
        let started = wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap()).unwrap();
        let Some(Server::Update(started)) = started.message else {
            panic!("run boundary before snapshot")
        };
        assert!(
            peer.next_frame().unwrap().is_none(),
            "snapshot waits for the preceding update ACK"
        );
        receive(
            &mut peer,
            Client::Ack(wire::Ack {
                applied: started.revision,
                ..Default::default()
            }),
        )
        .unwrap();
        let begin_bytes = peer.next_frame().unwrap().unwrap();
        let begin_size = begin_bytes.len();
        let begin = wire::ServerFrame::decode(begin_bytes).unwrap();
        let Some(Server::SnapshotBegin(begin)) = begin.message else {
            panic!("snapshot")
        };
        assert!(begin.size > peer.limits.credit_bytes);
        assert_eq!(
            receive(
                &mut peer,
                Client::Ack(wire::Ack {
                    applied: begin.revision.clone(),
                    ..Default::default()
                })
            ),
            Err(Error::InvalidAck)
        );
        let mut bytes = Vec::new();
        loop {
            let mut in_flight = begin_size;
            let before = bytes.len();
            while let Some(frame) = peer.next_frame().unwrap() {
                in_flight += frame.len();
                assert!(frame.len() <= to_usize(peer.limits.frame_bytes));
                assert!(to_u64(in_flight) <= peer.limits.credit_bytes);
                let Some(Server::SnapshotChunk(chunk)) =
                    wire::ServerFrame::decode(frame).unwrap().message
                else {
                    panic!("chunk")
                };
                assert_eq!(chunk.offset, to_u64(bytes.len()));
                bytes.extend_from_slice(&chunk.data);
            }
            assert!(bytes.len() > before);
            receive(
                &mut peer,
                Client::SnapshotAck(wire::SnapshotAck {
                    id: begin.id,
                    staged_bytes: to_u64(bytes.len()),
                }),
            )
            .unwrap();
            if to_u64(bytes.len()) == begin.size {
                break;
            }
        }
        assert_eq!(blake3::hash(&bytes).to_hex().as_str(), begin.hash);
        let snapshot = wire::Snapshot::decode(bytes.as_slice()).unwrap();
        let content = snapshot.nodes[0].content.as_ref().unwrap();
        assert_eq!(content.payloads, Vec::<PayloadReference>::new());
        let element = Element::decode(content.data.clone()).unwrap();
        let Some(element::Type::Markdown(markdown)) = element.r#type else {
            panic!("markdown")
        };
        assert_eq!(markdown.body, text);
        receive(
            &mut peer,
            Client::Ack(wire::Ack {
                applied: begin.revision,
                ..Default::default()
            }),
        )
        .unwrap();
        assert!(peer.next_frame().unwrap().is_none());
        put(&mut peer, "next");
        let next = wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap()).unwrap();
        assert!(matches!(next.message, Some(Server::Update(_))));
    }

    #[test]
    fn command_capacity_and_immutable_retry_are_enforced() {
        let mut limits = crate::default_limits();
        limits.pending_commands = 1;
        let mut peer = LocalSession::new("worker".into(), limits).unwrap();
        hello(&mut peer, None);
        receive(&mut peer, Client::Command(command())).unwrap();
        let mut changed = command();
        changed.request = Some(wire::command::Request::Stop(true));
        assert_eq!(
            receive(&mut peer, Client::Command(changed)),
            Err(Error::ConflictingCommand)
        );
        // Beyond the pending limit, the command fails alone: its outcome
        // says so, and the session goes on.
        let mut second = command();
        second.seq = 2;
        receive(&mut peer, Client::Command(second)).unwrap();
        let mut third = command();
        third.seq = 3;
        receive(&mut peer, Client::Command(third)).unwrap();
    }

    #[test]
    fn a_new_worker_explicitly_reports_loss_of_the_previous_runtime() {
        let mut peer = local();
        peer.receive(
            wire::ClientFrame {
                message: Some(Client::Hello(wire::Hello {
                    versions: vec![1],
                    tab_id: "tab".into(),
                    session_id: "previous".into(),
                    client_instance_id: "previous:client".into(),
                    ..Default::default()
                })),
                ..Default::default()
            },
            0,
        )
        .unwrap();
        let Some(Server::Welcome(welcome)) =
            wire::ServerFrame::decode(peer.next_frame().unwrap().unwrap())
                .unwrap()
                .message
        else {
            panic!("welcome")
        };
        assert!(welcome.recovered);
        assert!(!welcome.runtime_ready);
        assert_eq!(welcome.accepted_seq, 0);
    }
}
