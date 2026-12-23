// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The store of `bn.ext.server_state` in Redis
//! (`docs/specs/speci_issue_10067.md`, FR-7 and FR-10): each key's signed
//! value at `<prefix>:<key>`, each change published on the channel
//! `<prefix>` by the script that makes it, and the leases of locks at
//! `<prefix>-lock:<key>`, released only by their holder.

use std::sync::LazyLock;
use std::time::Duration;

use futures_util::StreamExt as _;
use futures_util::stream::BoxStream;
use redis::{Msg, Script};

use crate::{CacheError, ErrorKind, RedisStore, Result, failure, timed_out};

/// `prefix`, `key`, `value`, `ttl` in milliseconds or 0, `message`.
static SET: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local key = ARGV[1] .. ':' .. ARGV[2]
if tonumber(ARGV[4]) > 0 then
  redis.call('SET', key, ARGV[3], 'PX', ARGV[4])
else
  redis.call('SET', key, ARGV[3])
end
redis.call('PUBLISH', ARGV[1], ARGV[5])
return 1
",
    )
});

/// `prefix`, `key`, `message`: publishes only when the key was there.
static DELETE: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local deleted = redis.call('DEL', ARGV[1] .. ':' .. ARGV[2])
if deleted > 0 then
  redis.call('PUBLISH', ARGV[1], ARGV[3])
end
return deleted
",
    )
});

/// `prefix`, `key`, `value`: deletes the key only while it holds `value`,
/// so that of the callers that read it, one alone removes it.
static CLAIM: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local key = ARGV[1] .. ':' .. ARGV[2]
if redis.call('GET', key) == ARGV[3] then
  return redis.call('DEL', key)
end
return 0
",
    )
});

static COMPARE_EXCHANGE: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local key = ARGV[1] .. ':' .. ARGV[2]
local current = redis.call('GET', key)
if ARGV[3] == 'missing' then
  if current then return 0 end
elseif current ~= ARGV[4] then return 0 end
local ttl = tonumber(ARGV[6])
if ttl > 0 then redis.call('SET', key, ARGV[5], 'PX', ttl)
else redis.call('SET', key, ARGV[5]) end
return 1
",
    )
});

static GET_BOUNDED: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local key = ARGV[1] .. ':' .. ARGV[2]
if redis.call('STRLEN', key) > tonumber(ARGV[3]) then
  return redis.error_reply('state value exceeds read budget')
end
return redis.call('GET', key)
",
    )
});

/// `lock`, `token`, `lease`: renews the lease of its holder only.
static RENEW: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
if redis.call('GET', ARGV[1]) == ARGV[2] then
  return redis.call('PEXPIRE', ARGV[1], ARGV[3])
end
return 0
",
    )
});

/// `lock`, `token`: releases the lease of its holder only.
static RELEASE: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
if redis.call('GET', ARGV[1]) == ARGV[2] then
  return redis.call('DEL', ARGV[1])
end
return 0
",
    )
});

/// The values and the channel of one namespace's shared state.
#[derive(Debug)]
pub struct StateStore {
    store: RedisStore,
}

impl StateStore {
    /// The store at `url`, under `prefix` (`blitnoi:<namespace>:state`).
    ///
    /// # Errors
    ///
    /// When the URL cannot be used, or the certificates cannot be read.
    pub fn new(url: &str, ca_pem: Option<&[u8]>, prefix: &str, timeout: Duration) -> Result<Self> {
        RedisStore::new(url, ca_pem, prefix, timeout).map(|store| Self { store })
    }

    /// The server's host and port, or its socket: never its password.
    pub fn location(&self) -> &str {
        self.store.location()
    }

    fn lock_key(&self, key: &str) -> String {
        format!("{}-lock:{key}", self.store.prefix)
    }

    /// A key's value, if it has one.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn get(&self, key: &str) -> Result<Option<Vec<u8>>> {
        let key = format!("{}:{key}", self.store.prefix);
        self.store.run(|mut connection| async move {
            redis::cmd("GET")
                .arg(&key)
                .query_async(&mut connection)
                .await
        })
    }

    /// Fetch a value only if its complete size fits the caller's budget.
    /// Size validation and reading are one Redis operation.
    ///
    /// # Errors
    /// When the value is oversized, the store fails or does not answer in time.
    pub fn get_bounded(&self, key: &str, max_bytes: usize) -> Result<Option<Vec<u8>>> {
        self.store.run(|mut connection| async move {
            GET_BOUNDED
                .arg(&self.store.prefix)
                .arg(key)
                .arg(max_bytes)
                .invoke_async(&mut connection)
                .await
        })
    }

    /// A key's value, if it has one, and how long Redis keeps it still,
    /// read together: every replica then knows when a value expires,
    /// whichever replica set it.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn get_expiring(&self, key: &str) -> Result<Option<(Vec<u8>, Option<Duration>)>> {
        let key = format!("{}:{key}", self.store.prefix);
        let (value, ttl_ms): (Option<Vec<u8>>, i64) =
            self.store.run(|mut connection| async move {
                redis::pipe()
                    .atomic()
                    .cmd("GET")
                    .arg(&key)
                    .cmd("PTTL")
                    .arg(&key)
                    .query_async(&mut connection)
                    .await
            })?;
        // PTTL is -1 for a key without expiry, and -2 for none at all.
        let ttl = u64::try_from(ttl_ms).ok().map(Duration::from_millis);
        Ok(value.map(|value| (value, ttl)))
    }

    /// Sets a key's value, which expires after `ttl`, and publishes
    /// `message`, in one script.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn set(&self, key: &str, value: &[u8], ttl: Option<Duration>, message: &str) -> Result<()> {
        let ttl_ms = ttl.map_or(0, |ttl| {
            u64::try_from(ttl.as_millis()).unwrap_or(u64::MAX).max(1)
        });
        let prefix = self.store.prefix.as_str();
        self.store.run(|mut connection| async move {
            let mut invocation = SET.prepare_invoke();
            invocation
                .arg(prefix)
                .arg(key)
                .arg(value)
                .arg(ttl_ms)
                .arg(message);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|_| ())
        })
    }

    /// Deletes a key, and publishes `message` if it was there; returns
    /// whether it was.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn delete(&self, key: &str, message: &str) -> Result<bool> {
        let prefix = self.store.prefix.as_str();
        self.store.run(|mut connection| async move {
            let mut invocation = DELETE.prepare_invoke();
            invocation.arg(prefix).arg(key).arg(message);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|deleted| deleted > 0)
        })
    }

    /// Deletes a key if it still holds `value`; returns whether it did. Of
    /// the callers that read the same value, one alone gets `true`.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn claim(&self, key: &str, value: &[u8]) -> Result<bool> {
        let prefix = self.store.prefix.as_str();
        self.store.run(|mut connection| async move {
            let mut invocation = CLAIM.prepare_invoke();
            invocation.arg(prefix).arg(key).arg(value);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|claimed| claimed > 0)
        })
    }

    /// Publishes one successor of an exact checkpoint, fencing stale writers.
    /// `None` requires a missing key. The comparison and TTL update are atomic.
    ///
    /// # Errors
    /// When Redis is unavailable or the operation exceeds its timeout.
    pub fn compare_exchange(
        &self,
        key: &str,
        expected: Option<&[u8]>,
        value: &[u8],
        ttl: Option<Duration>,
    ) -> Result<bool> {
        let prefix = self.store.prefix.as_str();
        let ttl_ms = ttl.map_or(0, |ttl| {
            u64::try_from(ttl.as_millis()).unwrap_or(u64::MAX).max(1)
        });
        self.store.run(|mut connection| async move {
            COMPARE_EXCHANGE
                .prepare_invoke()
                .arg(prefix)
                .arg(key)
                .arg(if expected.is_some() {
                    "present"
                } else {
                    "missing"
                })
                .arg(expected.unwrap_or_default())
                .arg(value)
                .arg(ttl_ms)
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|changed| changed == 1)
        })
    }

    /// Publishes `message` on the channel.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn publish(&self, message: &str) -> Result<()> {
        let prefix = self.store.prefix.as_str();
        self.store.run(|mut connection| async move {
            redis::cmd("PUBLISH")
                .arg(prefix)
                .arg(message)
                .query_async::<i64>(&mut connection)
                .await
                .map(|_| ())
        })
    }

    /// The keys that have a value.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn keys(&self) -> Result<Vec<String>> {
        let head = format!("{}:", self.store.prefix);
        let pattern = format!("{head}*");
        let keys: Vec<String> = self.store.run(|mut connection| async move {
            let mut cursor = 0_u64;
            let mut found = Vec::new();
            loop {
                let (next, batch): (u64, Vec<String>) = redis::cmd("SCAN")
                    .arg(cursor)
                    .arg("MATCH")
                    .arg(&pattern)
                    .arg("COUNT")
                    .arg(500)
                    .query_async(&mut connection)
                    .await?;
                found.extend(batch);
                if next == 0 {
                    return Ok(found);
                }
                cursor = next;
            }
        })?;
        let mut keys: Vec<String> = keys
            .into_iter()
            .filter_map(|key| key.strip_prefix(&head).map(str::to_owned))
            .collect();
        keys.sort();
        Ok(keys)
    }

    /// Takes a key's lock for `lease`, unless another holder has it.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn acquire(&self, key: &str, token: &str, lease: Duration) -> Result<bool> {
        let lock = self.lock_key(key);
        let lease_ms = u64::try_from(lease.as_millis()).unwrap_or(u64::MAX).max(1);
        self.store.run(|mut connection| async move {
            redis::cmd("SET")
                .arg(&lock)
                .arg(token)
                .arg("NX")
                .arg("PX")
                .arg(lease_ms)
                .query_async::<Option<String>>(&mut connection)
                .await
                .map(|set| set.is_some())
        })
    }

    /// Extends the lease of the lock `token` holds; `false` when it lost it.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn renew(&self, key: &str, token: &str, lease: Duration) -> Result<bool> {
        let lock = self.lock_key(key);
        let lease_ms = u64::try_from(lease.as_millis()).unwrap_or(u64::MAX).max(1);
        self.store.run(|mut connection| async move {
            let mut invocation = RENEW.prepare_invoke();
            invocation.arg(&lock).arg(token).arg(lease_ms);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|renewed| renewed > 0)
        })
    }

    /// Releases the lock `token` holds, if it still does.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn release(&self, key: &str, token: &str) -> Result<()> {
        let lock = self.lock_key(key);
        self.store.run(|mut connection| async move {
            let mut invocation = RELEASE.prepare_invoke();
            invocation.arg(&lock).arg(token);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|_| ())
        })
    }

    /// Whether the server answers.
    ///
    /// # Errors
    ///
    /// When it cannot be reached or does not answer in time.
    pub fn ping(&self) -> Result<()> {
        self.store.ping()
    }

    /// A subscription to the channel, on a connection of its own.
    ///
    /// # Errors
    ///
    /// When the server cannot be reached or does not answer in time.
    pub fn subscribe(&self) -> Result<StateSubscription> {
        let timeout = self.store.timeout;
        let client = &self.store.client;
        let channel = self.store.prefix.as_str();
        blitnoi_storage::block_on(async move {
            let subscribing = async {
                let mut pubsub = client.get_async_pubsub().await?;
                pubsub.subscribe(channel).await?;
                redis::RedisResult::Ok(pubsub.into_on_message().boxed())
            };
            match tokio::time::timeout(timeout, subscribing).await {
                Ok(Ok(messages)) => Ok(StateSubscription {
                    messages: tokio::sync::Mutex::new(messages),
                }),
                Ok(Err(error)) => Err(failure(&error, timeout)),
                Err(_) => Err(timed_out(timeout)),
            }
        })
    }
}

/// The messages of the channel, as they come.
pub struct StateSubscription {
    messages: tokio::sync::Mutex<BoxStream<'static, Msg>>,
}

impl std::fmt::Debug for StateSubscription {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("StateSubscription").finish_non_exhaustive()
    }
}

impl StateSubscription {
    /// The next message, or `None` when none came within `timeout`, including
    /// time spent waiting for another reader of this subscription.
    ///
    /// # Errors
    ///
    /// When the channel was lost, as when the server restarts.
    pub fn next(&self, timeout: Duration) -> Result<Option<Vec<u8>>> {
        blitnoi_storage::block_on(async move {
            let receive = async {
                let mut messages = self.messages.lock().await;
                messages.next().await
            };
            match tokio::time::timeout(timeout, receive).await {
                Ok(Some(message)) => Ok(Some(message.get_payload_bytes().to_vec())),
                Ok(None) => Err(CacheError {
                    kind: ErrorKind::Unavailable,
                    message: "the channel of the shared state was lost".to_owned(),
                }),
                Err(_) => Ok(None),
            }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn subscription_timeout_includes_waiting_for_another_reader() {
        let subscription = std::sync::Arc::new(StateSubscription {
            messages: tokio::sync::Mutex::new(futures_util::stream::pending().boxed()),
        });
        let held = subscription.messages.try_lock().unwrap();
        let (sent, received) = std::sync::mpsc::channel();
        let reader = std::sync::Arc::clone(&subscription);
        let worker = std::thread::spawn(move || {
            sent.send(reader.next(Duration::from_millis(20))).unwrap();
        });
        let result = received.recv_timeout(Duration::from_secs(1));
        // Release the other reader even on failure, so the test cannot
        // leave a blocked thread behind.
        drop(held);
        worker.join().unwrap();
        assert!(
            result
                .expect("the lock exceeded the subscription timeout")
                .unwrap()
                .is_none()
        );
    }

    #[test]
    fn a_closed_subscription_reports_the_lost_channel() {
        let subscription = StateSubscription {
            messages: tokio::sync::Mutex::new(futures_util::stream::empty().boxed()),
        };
        let error = subscription.next(Duration::from_secs(1)).unwrap_err();
        assert_eq!(error.kind, ErrorKind::Unavailable);
    }

    #[test]
    fn a_timeout_does_not_consume_the_next_message() {
        let (sender, receiver) = tokio::sync::oneshot::channel();
        let stream = futures_util::stream::once(async move { receiver.await.unwrap() });
        let subscription = StateSubscription {
            messages: tokio::sync::Mutex::new(stream.boxed()),
        };
        assert!(
            subscription
                .next(Duration::from_millis(10))
                .unwrap()
                .is_none()
        );
        let message = Msg::from_value(&redis::Value::Array(vec![
            redis::Value::BulkString(b"message".to_vec()),
            redis::Value::BulkString(b"state".to_vec()),
            redis::Value::BulkString(b"changed".to_vec()),
        ]))
        .unwrap();
        sender.send(message).unwrap();
        assert_eq!(
            subscription.next(Duration::from_secs(1)).unwrap(),
            Some(b"changed".to_vec())
        );
    }

    #[test]
    fn state_stores_check_their_url() {
        let refused = StateStore::new("http://x", None, "blitnoi:t:state", Duration::from_secs(1));
        assert!(matches!(
            refused,
            Err(CacheError {
                kind: ErrorKind::InvalidUrl,
                ..
            })
        ));
        let store = StateStore::new(
            "redis://127.0.0.1:1/0",
            None,
            "blitnoi:t:state",
            Duration::from_secs(1),
        )
        .unwrap();
        assert_eq!(store.lock_key("k"), "blitnoi:t:state-lock:k");
    }
}
