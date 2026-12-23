// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Widget values sent apart from their command (`docs/specs/session_protocol.md`,
//! S-20, *2026-12-03*).
//!
//! A widget value larger than a frame, such as the image a component returns
//! in its value, does not travel in the command that sends it: the browser
//! first stores it at `PUT /_blitnoi/blob/<scope>/<hash>`, with the session's
//! credentials, then sends the command with a `ValueReference` in its place.
//! The command stays small: it counts against the pending limits as the
//! browser counts it, and the socket keeps carrying acknowledgements while the
//! value travels on a request of its own. The value's bound is Streamlit's:
//! `server.maxMessageSize` (and `server.maxWidgetStateSize`), what a browser
//! message may carry there.
//!
//! A stored value waits for its command for `outcomeAgeMs` at most; the
//! command takes it when it is admitted, and gives it back to its run when it
//! is dispatched. A command whose value is not held (the server restarted, the
//! value expired or was evicted) is rejected with `value_unavailable`, and the
//! browser stores it again and sends the command once more.
use std::collections::HashMap;
use std::sync::Arc;

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::header::CACHE_CONTROL;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse as _, Response};
use blitnoi_delta::{MemoryLease, wire};
use blitnoi_proto::WidgetState;
use prost::Message as _;

use crate::script::ScriptRunner;
use crate::session::App;
use crate::session_replica::MEMORY;

/// Bodies above this are hashed and decoded off the runtime's threads.
const BLOCKING_BYTES: usize = 1024 * 1024;

/// The largest value a command may reference, encoded, which
/// `Welcome.limits.value_bytes` advertises: the largest message a browser may
/// send to `app`, as `HttpOptions::max_received_bytes` says. A session holds
/// that much at most of values awaiting their commands.
pub(crate) fn max_value_bytes(app: &App) -> usize {
    app.http_options().max_received_bytes()
}

/// A value the browser stored: its encoded `WidgetState`, checked to decode,
/// with the widget it is of and whether it is an event, and the memory it
/// takes, reserved from the process budget.
#[derive(Debug)]
pub(crate) struct StoredValue {
    pub(crate) bytes: Bytes,
    widget_id: String,
    event: bool,
    _memory: MemoryLease,
}

impl StoredValue {
    pub(crate) fn decode(&self) -> Result<WidgetState, blitnoi_delta::Error> {
        WidgetState::decode(self.bytes.clone())
            .map_err(|_invalid| blitnoi_delta::Error::InvalidMessage)
    }
}

#[derive(Debug)]
struct Staged {
    value: Arc<StoredValue>,
    stored: u64,
    expires: u64,
}

/// A session's values: those stored and awaiting their command, by hash, and
/// those its admitted commands hold until they run.
#[derive(Debug, Default)]
pub(crate) struct Values {
    staged: HashMap<String, Staged>,
    staged_bytes: usize,
    attached: HashMap<(String, u64), Vec<Arc<StoredValue>>>,
}

impl Values {
    /// Holds `value` as `hash` until `now + age`, within `capacity` bytes:
    /// the oldest values give way to it. `false` for a value larger than the
    /// capacity.
    pub(crate) fn stage(
        &mut self,
        hash: String,
        value: Arc<StoredValue>,
        now: u64,
        age: u64,
        capacity: usize,
    ) -> bool {
        self.expire(now);
        let expires = now.saturating_add(age);
        if let Some(staged) = self.staged.get_mut(&hash) {
            staged.expires = expires;
            return true;
        }
        let size = value.bytes.len();
        if size > capacity {
            return false;
        }
        while self.staged_bytes.saturating_add(size) > capacity {
            let Some(oldest) = self
                .staged
                .iter()
                .min_by_key(|(_, staged)| staged.stored)
                .map(|(name, _)| name.clone())
            else {
                break;
            };
            self.remove(&oldest);
        }
        self.staged_bytes = self.staged_bytes.saturating_add(size);
        self.staged.insert(
            hash,
            Staged {
                value,
                stored: now,
                expires,
            },
        );
        true
    }

    fn remove(&mut self, hash: &str) {
        if let Some(staged) = self.staged.remove(hash) {
            self.staged_bytes = self.staged_bytes.saturating_sub(staged.value.bytes.len());
        }
    }

    fn expire(&mut self, now: u64) {
        let expired: Vec<String> = self
            .staged
            .iter()
            .filter(|(_, staged)| staged.expires <= now)
            .map(|(hash, _)| hash.clone())
            .collect();
        for hash in expired {
            self.remove(&hash);
        }
    }

    /// Gives the command `(id, seq)` the values it references, in their
    /// order: each must be stored, of its size, of its widget, and an event
    /// exactly when the reference says so. The values stay stored for
    /// another command that sends them again.
    ///
    /// # Errors
    ///
    /// `value_unavailable` for a value not stored (or expired), and
    /// `invalid_value` for one that does not match its reference.
    pub(crate) fn attach(
        &mut self,
        id: &str,
        seq: u64,
        references: &[wire::ValueReference],
        now: u64,
    ) -> Result<(), &'static str> {
        self.expire(now);
        let mut values = Vec::with_capacity(references.len());
        for reference in references {
            let Some(staged) = self.staged.get(&reference.hash) else {
                return Err("value_unavailable");
            };
            let value = &staged.value;
            if u64::try_from(value.bytes.len()).ok() != Some(reference.size)
                || value.widget_id != reference.widget_id
                || value.event != reference.event
            {
                return Err("invalid_value");
            }
            values.push(Arc::clone(value));
        }
        self.attached.insert((id.to_owned(), seq), values);
        Ok(())
    }

    /// The values of the command `(id, seq)`, which it now runs with.
    pub(crate) fn take(&mut self, id: &str, seq: u64) -> Option<Vec<Arc<StoredValue>>> {
        self.attached.remove(&(id.to_owned(), seq))
    }

    /// Lets go of the values of the commands that will not run: superseded,
    /// rejected or cancelled before their turn.
    pub(crate) fn retain(&mut self, mut runs: impl FnMut(&str, u64) -> bool) {
        self.attached.retain(|(id, seq), _| runs(id, *seq));
    }

    #[cfg(test)]
    fn attached(&self) -> usize {
        self.attached.len()
    }
}

/// Puts the values a command took back in its widget list: the rerun's
/// widget states, or the patch's changes.
///
/// # Errors
///
/// [`blitnoi_delta::Error::InvalidMessage`] for a value that does not decode,
/// or a command that is neither a rerun nor a patch.
pub(crate) fn restore(
    request: &mut Option<wire::command::Request>,
    values: &[Arc<StoredValue>],
) -> Result<(), blitnoi_delta::Error> {
    if values.is_empty() {
        return Ok(());
    }
    let widgets = match request {
        Some(wire::command::Request::Rerun(state)) => {
            &mut state
                .widget_states
                .get_or_insert_with(Default::default)
                .widgets
        }
        Some(wire::command::Request::WidgetPatch(patch)) => &mut patch.changes,
        _ => return Err(blitnoi_delta::Error::InvalidMessage),
    };
    widgets.reserve(values.len());
    for value in values {
        widgets.push(value.decode()?);
    }
    Ok(())
}

fn failure(status: StatusCode, code: &'static str) -> Response {
    crate::session_metrics::count(crate::session_metrics::VALUES, code);
    (status, [(CACHE_CONTROL, "no-store")], code).into_response()
}

fn is_hash(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// The checks of a stored value: its hash, and a `WidgetState` of a widget.
fn check(bytes: &Bytes, hash: &str) -> Result<(String, bool), &'static str> {
    if blake3::hash(bytes).to_hex().as_str() != hash {
        return Err("value_integrity");
    }
    let state = WidgetState::decode(bytes.clone()).map_err(|_invalid| "invalid_value")?;
    if state.id.is_empty() || state.id.len() > 4096 || state.value.is_none() {
        return Err("invalid_value");
    }
    Ok((state.id.clone(), blitnoi_delta::is_event(&state)))
}

/// `PUT /_blitnoi/blob/<scope>/<hash>`: stores a widget value for the
/// session the request's credentials name (`X-Blitnoi-Session`, `-Ticket`,
/// `-Tab`, and the viewer's identity, as for its payloads). `204` once
/// stored; `404` for a session not authorized, `400` for a body that is not
/// a widget value of that hash, `413` beyond the limit, and `503` while the
/// process's memory budget cannot hold it, which the browser retries.
pub(crate) async fn put(
    State(app): State<Arc<App>>,
    State(runner): State<Arc<dyn ScriptRunner>>,
    Path((scope, hash)): Path<(String, String)>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if !is_hash(&hash) {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    }
    let limit = max_value_bytes(&app);
    if body.is_empty() || body.len() > limit {
        return failure(StatusCode::PAYLOAD_TOO_LARGE, "resource_exhausted");
    }
    let Some(replica) =
        crate::session_payload::authorized_replica(&app, &runner, &scope, &headers, false).await
    else {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    };
    let checked = if body.len() > BLOCKING_BYTES {
        let (body, hash) = (body.clone(), hash.clone());
        tokio::task::spawn_blocking(move || check(&body, &hash))
            .await
            .unwrap_or(Err("invalid_value"))
    } else {
        check(&body, &hash)
    };
    let (widget_id, event) = match checked {
        Ok(value) => value,
        Err(code) => return failure(StatusCode::BAD_REQUEST, code),
    };
    let Ok(memory) = MEMORY.reserve(body.len().saturating_add(512)) else {
        crate::session_metrics::count(crate::session_metrics::REFUSALS, "memory");
        return failure(StatusCode::SERVICE_UNAVAILABLE, "resource_exhausted");
    };
    let value = Arc::new(StoredValue {
        bytes: body,
        widget_id,
        event,
        _memory: memory,
    });
    let now = replica.now();
    let mut state = replica.lock();
    if state.fault.is_some() {
        return failure(StatusCode::NOT_FOUND, "content_unavailable");
    }
    let age = u64::from(state.limits.outcome_age_ms);
    if !state.values.stage(hash, value, now, age, limit) {
        return failure(StatusCode::PAYLOAD_TOO_LARGE, "resource_exhausted");
    }
    drop(state);
    crate::session_metrics::count(crate::session_metrics::VALUES, "stored");
    (StatusCode::NO_CONTENT, [(CACHE_CONTROL, "no-store")]).into_response()
}

#[cfg(test)]
mod tests {
    use super::*;
    use blitnoi_delta::MemoryBudget;
    use blitnoi_proto::widget_state::Value;

    fn value(id: &str, text: &str, event: bool) -> (String, Arc<StoredValue>) {
        let state = WidgetState {
            id: id.into(),
            value: Some(if event {
                Value::StringTriggerValue(blitnoi_proto::StringTriggerValue {
                    data: Some(text.into()),
                })
            } else {
                Value::JsonValue(text.into())
            }),
        };
        let bytes = Bytes::from(state.encode_to_vec());
        let hash = blake3::hash(&bytes).to_hex().to_string();
        assert_eq!(check(&bytes, &hash), Ok((id.to_owned(), event)));
        let budget = Arc::new(MemoryBudget::new(1 << 30));
        let memory = budget.reserve(bytes.len()).unwrap();
        (
            hash,
            Arc::new(StoredValue {
                bytes,
                widget_id: id.into(),
                event,
                _memory: memory,
            }),
        )
    }

    fn reference(hash: &str, value: &StoredValue) -> wire::ValueReference {
        wire::ValueReference {
            widget_id: value.widget_id.clone(),
            hash: hash.into(),
            size: u64::try_from(value.bytes.len()).unwrap_or(u64::MAX),
            event: value.event,
        }
    }

    #[test]
    fn a_command_takes_the_values_it_references_and_runs_with_them() {
        let mut values = Values::default();
        let (image, stored) = value("flow", &"A".repeat(100_000), false);
        assert!(values.stage(image.clone(), Arc::clone(&stored), 0, 1000, 1 << 20));
        values
            .attach("tab", 1, &[reference(&image, &stored)], 10)
            .unwrap();
        // The value stays stored: a rerun behind may send it again.
        values
            .attach("tab", 2, &[reference(&image, &stored)], 10)
            .unwrap();
        let mut request = Some(wire::command::Request::Rerun(blitnoi_proto::ClientState {
            widget_states: Some(blitnoi_proto::WidgetStates {
                widgets: vec![WidgetState {
                    id: "small".into(),
                    value: Some(Value::IntValue(1)),
                }],
            }),
            ..Default::default()
        }));
        restore(&mut request, &values.take("tab", 1).unwrap()).unwrap();
        let Some(wire::command::Request::Rerun(state)) = request else {
            panic!("a rerun")
        };
        let widgets = state.widget_states.unwrap().widgets;
        assert_eq!(widgets.len(), 2);
        assert_eq!(widgets[1].id, "flow");
        assert!(values.take("tab", 1).is_none());
        // The second command was superseded: its values go.
        values.retain(|_, _| false);
        assert_eq!(values.attached(), 0);
    }

    #[test]
    fn a_value_not_held_or_not_matching_its_reference_is_refused() {
        let mut values = Values::default();
        let (image, stored) = value("flow", "{}", false);
        assert_eq!(
            values.attach("tab", 1, &[reference(&image, &stored)], 0),
            Err("value_unavailable")
        );
        assert!(values.stage(image.clone(), Arc::clone(&stored), 0, 100, 1 << 20));
        let mut wrong = reference(&image, &stored);
        wrong.widget_id = "other".into();
        assert_eq!(values.attach("tab", 1, &[wrong], 0), Err("invalid_value"));
        let mut not_event = reference(&image, &stored);
        not_event.event = true;
        assert_eq!(
            values.attach("tab", 1, &[not_event], 0),
            Err("invalid_value")
        );
        // Past its age, the value is gone.
        assert_eq!(
            values.attach("tab", 1, &[reference(&image, &stored)], 100),
            Err("value_unavailable")
        );
    }

    #[test]
    fn stored_values_stay_within_their_capacity_the_oldest_giving_way() {
        let mut values = Values::default();
        let (first, a) = value("a", &"A".repeat(600), false);
        let (second, b) = value("b", &"B".repeat(600), false);
        let capacity = a.bytes.len() + 10;
        assert!(values.stage(first.clone(), Arc::clone(&a), 0, 1000, capacity));
        assert!(values.stage(second.clone(), Arc::clone(&b), 1, 1000, capacity));
        assert_eq!(
            values.attach("tab", 1, &[reference(&first, &a)], 2),
            Err("value_unavailable")
        );
        values
            .attach("tab", 1, &[reference(&second, &b)], 2)
            .unwrap();
        let (large, c) = value("c", &"C".repeat(2000), false);
        assert!(!values.stage(large, c, 3, 1000, capacity));
    }

    #[test]
    fn a_stored_value_must_be_a_widget_value_of_its_hash() {
        let (hash, stored) = value("submit", "hello", true);
        assert!(stored.event);
        assert_eq!(
            check(&stored.bytes, &"0".repeat(64)),
            Err("value_integrity")
        );
        let junk = Bytes::from_static(b"\xff\xff\xff");
        let junk_hash = blake3::hash(&junk).to_hex().to_string();
        assert_eq!(check(&junk, &junk_hash), Err("invalid_value"));
        let unnamed = Bytes::from(
            WidgetState {
                id: String::new(),
                value: Some(Value::IntValue(1)),
            }
            .encode_to_vec(),
        );
        let unnamed_hash = blake3::hash(&unnamed).to_hex().to_string();
        assert_eq!(check(&unnamed, &unnamed_hash), Err("invalid_value"));
        assert!(is_hash(&hash));
        assert!(!is_hash(&hash.to_uppercase()));
    }
}
