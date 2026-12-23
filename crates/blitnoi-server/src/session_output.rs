// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Script output routing. Replication publishes bounded state directly; a slow
//! or disconnected socket cannot fill a channel and block its script thread.
use crate::session_replica::Replica;
use bytes::Bytes;
use std::ops::Deref;
use std::sync::Arc;
use tokio::sync::mpsc;

/// Where a session's encoded messages go: to its replica, for a browser's
/// session, or to a channel, for the sessions of the agent API and of tests.
#[derive(Clone)]
pub(crate) struct Output {
    channel: mpsc::Sender<Bytes>,
    replica: Option<Arc<Replica>>,
}

impl From<mpsc::Sender<Bytes>> for Output {
    fn from(channel: mpsc::Sender<Bytes>) -> Self {
        Self {
            channel,
            replica: None,
        }
    }
}

impl Deref for Output {
    type Target = mpsc::Sender<Bytes>;
    fn deref(&self) -> &Self::Target {
        &self.channel
    }
}

impl Output {
    pub(crate) const fn replicated(channel: mpsc::Sender<Bytes>, replica: Arc<Replica>) -> Self {
        Self {
            channel,
            replica: Some(replica),
        }
    }
    pub(crate) const fn replica(&self) -> Option<&Arc<Replica>> {
        self.replica.as_ref()
    }
    pub(crate) fn try_send(&self, bytes: Bytes) -> Result<(), mpsc::error::TrySendError<Bytes>> {
        if let Some(replica) = &self.replica {
            if replica.publish(bytes.clone()) {
                Ok(())
            } else {
                Err(mpsc::error::TrySendError::Closed(bytes))
            }
        } else {
            self.channel.try_send(bytes)
        }
    }
    pub(crate) async fn send(&self, bytes: Bytes) -> Result<(), mpsc::error::SendError<Bytes>> {
        if let Some(replica) = &self.replica {
            let decoded = <blitnoi_proto::ForwardMsg as prost::Message>::decode(bytes.clone()).ok();
            while replica.writable().await {
                let published = decoded.as_ref().map_or_else(
                    || replica.publish(bytes.clone()),
                    |message| replica.publish_sized(message.clone(), Some(bytes.len())),
                );
                if published {
                    return Ok(());
                }
                // A save that began between the wait and the publication is
                // waited for again; any other refusal (a fault, or a run
                // whose budget is spent) is final, rather than a loop that
                // never yields.
                let state = replica.lock();
                if state.fault.is_some() || !state.saving {
                    break;
                }
            }
            Err(mpsc::error::SendError(bytes))
        } else {
            self.channel.send(bytes).await
        }
    }
}
