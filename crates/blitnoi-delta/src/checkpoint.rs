// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! A self-contained server checkpoint. Authentication, atomic publication and
//! ownership acquisition must precede restoration; this module validates its
//! internal references and never runs a recovered command.
use crate::{Commands, ContentStore, Error, ReplicatedSession, to_u64, to_usize, wire};
use bytes::Bytes;
use prost::Message as _;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

#[derive(Debug)]
pub struct Restored {
    pub tree: ReplicatedSession,
    pub commands: Commands,
}

/// Capture at a runtime barrier, together with the permitted Python state.
/// The storage layer signs and atomically names that combined artifact.
///
/// # Errors
///
/// [`Error::InvalidMessage`] without a fencing token, an owner scope or an
/// app build, and [`Error::ResourceExhausted`] beyond `max_bytes`.
pub fn checkpoint(
    tree: &ReplicatedSession,
    commands: &Commands,
    app_build: &str,
    owner_scope: &str,
    fencing_token: u64,
    max_bytes: usize,
) -> Result<Bytes, Error> {
    encode_checkpoint(
        &capture_checkpoint(tree, commands, app_build, owner_scope, fencing_token)?,
        max_bytes,
    )
}

/// The first half of [`checkpoint`]: what the session holds at the barrier.
///
/// Its payloads are shared rather than copied. A caller that holds a lock
/// over the session takes this under it, and encodes after, without it.
///
/// # Errors
///
/// [`Error::InvalidMessage`] without a fencing token, an owner scope or an
/// app build.
pub fn capture_checkpoint(
    tree: &ReplicatedSession,
    commands: &Commands,
    app_build: &str,
    owner_scope: &str,
    fencing_token: u64,
) -> Result<wire::Checkpoint, Error> {
    if fencing_token == 0 || owner_scope.is_empty() || app_build.is_empty() {
        return Err(Error::InvalidMessage);
    }
    let mut lease = tree.snapshot();
    lease.snapshot.effects.clear();
    lease.snapshot.outcomes.clear();
    let external: HashSet<_> = lease
        .snapshot
        .nodes
        .iter()
        .filter_map(|node| node.content.as_ref())
        .flat_map(|content| {
            content
                .payloads
                .iter()
                .map(|reference| reference.hash.as_str())
        })
        .collect();
    let mut hashes = HashSet::new();
    let blobs = lease
        .payloads()
        .filter(|blob| external.contains(blob.hash.as_str()) && hashes.insert(blob.hash.clone()))
        .map(|blob| wire::CheckpointBlob {
            hash: blob.hash.clone(),
            data: blob.transfer(),
        })
        .collect();
    Ok(wire::Checkpoint {
        format_version: 1,
        app_build: app_build.into(),
        owner_scope: owner_scope.into(),
        fencing_token,
        snapshot: Some(lease.snapshot),
        clients: commands.checkpoint(),
        effects: Some(tree.effect_checkpoint()),
        blobs,
    })
}

/// The second half of [`checkpoint`]: the captured checkpoint's bytes.
///
/// # Errors
///
/// [`Error::ResourceExhausted`] beyond `max_bytes`.
pub fn encode_checkpoint(value: &wire::Checkpoint, max_bytes: usize) -> Result<Bytes, Error> {
    if value.encoded_len() > max_bytes {
        return Err(Error::ResourceExhausted);
    }
    Ok(value.encode_to_vec().into())
}

/// Restore only after the storage layer acquired `next_fence` using CAS. A
/// checkpoint from another owner scope/build, or from the future, is rejected.
///
/// # Errors
///
/// [`Error::ResourceExhausted`] for a checkpoint beyond the limits,
/// [`Error::InvalidMessage`] for one that does not decode, belongs to another
/// scope, build or fence, or carries blobs that do not match their hashes or
/// that nothing references; and the errors of restoring the tree and the
/// commands.
pub fn restore_checkpoint(
    bytes: Bytes,
    app_build: &str,
    owner_scope: &str,
    next_fence: u64,
    limits: wire::Limits,
    store: Arc<ContentStore>,
    now: u64,
) -> Result<Restored, Error> {
    if to_u64(bytes.len()) > limits.snapshot_bytes {
        return Err(Error::ResourceExhausted);
    }
    #[expect(
        clippy::map_err_ignore,
        reason = "errors are bounded codes that carry no data"
    )]
    let value = wire::Checkpoint::decode(bytes).map_err(|_| Error::InvalidMessage)?;
    if value.format_version != 1
        || value.app_build != app_build
        || value.owner_scope != owner_scope
        || value.fencing_token == 0
        || value.fencing_token >= next_fence
        || value.clients.len() > 8
        || value.blobs.len() > to_usize(limits.max_nodes)
    {
        return Err(Error::InvalidMessage);
    }
    let snapshot = value.snapshot.ok_or(Error::InvalidMessage)?;
    let mut payloads = HashMap::new();
    let mut total = 0_usize;
    for blob in value.blobs {
        total = total.saturating_add(blob.data.len()).saturating_add(256);
        if to_u64(total) > limits.state_bytes {
            return Err(Error::ResourceExhausted);
        }
        if blob.hash.len() != 64
            || blake3::hash(&blob.data).to_hex().as_str() != blob.hash
            || payloads.insert(blob.hash, blob.data).is_some()
        {
            return Err(Error::InvalidMessage);
        }
    }
    // Extra blobs are not an unauthenticated store or an implicit grant.
    let referenced: HashSet<_> = snapshot
        .nodes
        .iter()
        .filter_map(|n| n.content.as_ref())
        .flat_map(|c| c.payloads.iter().map(|p| p.hash.as_str()))
        .collect();
    if payloads
        .keys()
        .any(|hash| !referenced.contains(hash.as_str()))
    {
        return Err(Error::InvalidMessage);
    }
    let tree = ReplicatedSession::restore(
        snapshot,
        value.effects.ok_or(Error::InvalidMessage)?,
        limits,
        store,
        |hash| payloads.get(hash).cloned(),
    )?;
    let commands = Commands::restore(value.clients, &limits, now)?;
    Ok(Restored { tree, commands })
}

#[cfg(test)]
mod tests {
    use super::*;
    use blitnoi_proto::{ClientState, ForwardMsg, NewSession, forward_msg};

    #[test]
    fn checkpoint_is_complete_and_recovery_never_reexecutes_a_command() {
        let limits = crate::default_limits();
        let store = Arc::new(ContentStore::new(1024 * 1024, 100));
        let mut tree = ReplicatedSession::new("epoch".into(), limits, Arc::clone(&store)).unwrap();
        tree.ingest(
            ForwardMsg {
                metadata: Some(blitnoi_proto::ForwardMsgMetadata {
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
        let mut commands = Commands::new(&limits);
        commands.register("client".into()).unwrap();
        commands
            .admit(
                wire::Command {
                    client_instance_id: "client".into(),
                    seq: 1,
                    request: Some(wire::command::Request::Rerun(ClientState::default())),
                    ..Default::default()
                },
                1,
            )
            .unwrap();
        assert!(commands.next_command(2).is_some());
        let bytes = checkpoint(
            &tree,
            &commands,
            "build",
            "session",
            1,
            usize::try_from(limits.snapshot_bytes).unwrap(),
        )
        .unwrap();
        for (build, scope, fence) in [
            ("other", "session", 2),
            ("build", "other", 2),
            ("build", "session", 1),
        ] {
            restore_checkpoint(
                bytes.clone(),
                build,
                scope,
                fence,
                limits,
                Arc::clone(&store),
                0,
            )
            .unwrap_err();
        }
        let mut restored =
            restore_checkpoint(bytes, "build", "session", 2, limits, store, 0).unwrap();
        assert_eq!(restored.tree.revision(), tree.revision());
        assert!(!restored.tree.runtime_ready());
        assert!(restored.commands.next_command(0).is_none());
        assert_eq!(
            restored.commands.checkpoint()[0].records[0]
                .outcome
                .as_ref()
                .unwrap()
                .status,
            i32::from(wire::command_outcome::Status::OutcomeUnknown)
        );
    }
}
