// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Cache store for Blitnoï: the built-in Redis backend of the shared
//! `st.cache_data` (`docs/specs/speci_issue_5849.md`, step 3). It runs on the
//! tokio runtime of `blitnoi-storage`, with rustls on `ring`, and each
//! operation is one round trip, a Lua script:
//!
//! - an entry lives at `<function>:<namespace generation>.<function
//!   generation>:<key>`, so that a clear is an `INCR` every replica sees at
//!   once, and a value computed before it lands where nobody reads (H4);
//! - its `ttl` is Redis's own, and its age comes from `PTTL`, with no clock
//!   agreement between hosts (H5);
//! - the entries of a function's generation are indexed by last use in a
//!   sorted set, trimmed to `max_entries` on each write (H6).

use std::collections::HashMap;
use std::fmt;
use std::sync::{LazyLock, Mutex, Once, PoisonError};
use std::time::{Duration, Instant};

mod object;
mod state;

pub use object::{ObjectFetched, ObjectStore};
use redis::aio::{ConnectionManager, ConnectionManagerConfig};
use redis::{Client, ConnectionAddr, IntoConnectionInfo as _, RedisError, Script, TlsCertificates};
pub use state::{StateStore, StateSubscription};

/// What went wrong.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ErrorKind {
    /// The URL cannot be used.
    InvalidUrl,
    /// The certificate authorities cannot be read.
    InvalidCa,
    /// The store did not answer in time.
    Timeout,
    /// The store cannot be reached, or refused the operation.
    Unavailable,
}

/// An error of the store, whose message holds no password.
#[derive(Clone, Debug)]
pub struct CacheError {
    pub kind: ErrorKind,
    pub message: String,
}

impl fmt::Display for CacheError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for CacheError {}

pub type Result<T> = std::result::Result<T, CacheError>;

/// An entry as read.
///
/// Its bytes, the milliseconds it has left (`-1` without expiry, `-2` when
/// absent), and the generations it was read under, which a write of the
/// value computed after this read passes back.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Fetched {
    pub value: Option<Vec<u8>>,
    pub ttl_left_ms: i64,
    pub generations: (String, String),
}

/// How often at most a hit moves its key in the index (§9, Q4).
const TOUCH_INTERVAL: Duration = Duration::from_secs(1);
/// How many keys' last moves are remembered, beyond which all are forgotten.
const TOUCHED_LIMIT: usize = 100_000;

/// `prefix`, `function`, `key`, `touch`: the entry, the milliseconds it has
/// left, and the generations.
static FETCH: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local ng = redis.call('GET', ARGV[1] .. ':gen') or '0'
local fg = redis.call('GET', ARGV[2] .. ':gen') or '0'
local base = ARGV[2] .. ':' .. ng .. '.' .. fg
local entry = base .. ':' .. ARGV[3]
local value = redis.call('GET', entry)
if not value then
  return {false, -2, ng, fg}
end
local left = redis.call('PTTL', entry)
if ARGV[4] == '1' then
  local now = redis.call('TIME')
  local score = tonumber(now[1]) * 1000000 + tonumber(now[2])
  redis.call('ZADD', base .. ':index', 'XX', score, ARGV[3])
end
return {value, left, ng, fg}
",
    )
});

/// `prefix`, `function`, `key`, `value`, `ttl` in milliseconds or 0,
/// `max_entries` or 0, and the generations the value was computed under, or
/// empty for the current ones.
static STORE: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local ng = ARGV[7]
if ng == '' then ng = redis.call('GET', ARGV[1] .. ':gen') or '0' end
local fg = ARGV[8]
if fg == '' then fg = redis.call('GET', ARGV[2] .. ':gen') or '0' end
local base = ARGV[2] .. ':' .. ng .. '.' .. fg
local index = base .. ':index'
local ttl = tonumber(ARGV[5])
if ttl > 0 then
  redis.call('SET', base .. ':' .. ARGV[3], ARGV[4], 'PX', ttl)
else
  redis.call('SET', base .. ':' .. ARGV[3], ARGV[4])
end
local now = redis.call('TIME')
redis.call('ZADD', index, tonumber(now[1]) * 1000000 + tonumber(now[2]), ARGV[3])
if ttl > 0 and redis.call('PTTL', index) < ttl then
  redis.call('PEXPIRE', index, ttl)
end
redis.call('SADD', ARGV[1] .. ':functions', ARGV[2])
local limit = tonumber(ARGV[6])
if limit > 0 then
  local count = redis.call('ZCARD', index)
  if count > limit then
    -- The least recently used, but never the entry just written, whatever
    -- entries share its microsecond.
    local oldest = {}
    for _, member in ipairs(redis.call('ZRANGE', index, 0, count - limit)) do
      if member ~= ARGV[3] and #oldest < count - limit then
        table.insert(oldest, member)
      end
    end
    for _, member in ipairs(oldest) do
      redis.call('UNLINK', base .. ':' .. member)
    end
    if #oldest > 0 then
      redis.call('ZREM', index, unpack(oldest))
    end
  end
end
return 1
",
    )
});

/// `prefix`, `function`, `key`.
static DELETE: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local ng = redis.call('GET', ARGV[1] .. ':gen') or '0'
local fg = redis.call('GET', ARGV[2] .. ':gen') or '0'
local base = ARGV[2] .. ':' .. ng .. '.' .. fg
redis.call('UNLINK', base .. ':' .. ARGV[3])
redis.call('ZREM', base .. ':index', ARGV[3])
return 1
",
    )
});

/// `prefix`, and a function, or empty for every function of the
/// namespace: deletes the entries of the current generation, then starts
/// the next one; returns how many entries it deleted.
static CLEAR: LazyLock<Script> = LazyLock::new(|| {
    Script::new(
        "
local ng = redis.call('GET', ARGV[1] .. ':gen') or '0'
local function drop(fn)
  local fg = redis.call('GET', fn .. ':gen') or '0'
  local base = fn .. ':' .. ng .. '.' .. fg
  local removed = 0
  for _, member in ipairs(redis.call('ZRANGE', base .. ':index', 0, -1)) do
    removed = removed + redis.call('UNLINK', base .. ':' .. member)
  end
  redis.call('UNLINK', base .. ':index')
  return removed
end
local removed = 0
if ARGV[2] == '' then
  for _, fn in ipairs(redis.call('SMEMBERS', ARGV[1] .. ':functions')) do
    removed = removed + drop(fn)
  end
  redis.call('INCR', ARGV[1] .. ':gen')
else
  removed = drop(ARGV[2])
  redis.call('INCR', ARGV[2] .. ':gen')
end
return removed
",
    )
});

/// Installs `ring` as rustls's provider, which the `redis` crate's TLS
/// config builds on, as the rest of Blitnoï does (5849, H8).
fn install_crypto() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        // Another part of the process may have installed the provider already.
        #[expect(
            deprecated,
            reason = "rustls deprecates ring for having no post-quantum key exchange; \
                      Blitnoï keeps it, as aws-lc needs a C toolchain to build"
        )]
        drop(rustls::crypto::ring::default_provider().install_default());
    });
}

fn invalid_url(message: &str) -> CacheError {
    CacheError {
        kind: ErrorKind::InvalidUrl,
        message: message.to_owned(),
    }
}

pub(crate) fn timed_out(timeout: Duration) -> CacheError {
    CacheError {
        kind: ErrorKind::Timeout,
        message: format!("timed out after {:.1} s", timeout.as_secs_f64()),
    }
}

pub(crate) fn failure(error: &RedisError, timeout: Duration) -> CacheError {
    if error.is_timeout() {
        return timed_out(timeout);
    }
    CacheError {
        kind: ErrorKind::Unavailable,
        message: error.to_string(),
    }
}

/// A Redis server that keeps the entries of one namespace.
pub struct RedisStore {
    client: Client,
    connection: tokio::sync::Mutex<Option<ConnectionManager>>,
    prefix: String,
    timeout: Duration,
    location: String,
    touched: Mutex<HashMap<String, Instant>>,
}

/// The URL may hold a password: only the prefix shows.
impl fmt::Debug for RedisStore {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("RedisStore")
            .field("prefix", &self.prefix)
            .finish_non_exhaustive()
    }
}

impl RedisStore {
    /// The store at `url`, whose keys start with `prefix`
    /// (`blitnoi:<namespace>:<format>`), trusting `ca_pem` rather than the
    /// system's store for `rediss://`. Nothing connects before the first
    /// operation, and each waits at most `timeout`.
    ///
    /// # Errors
    ///
    /// When the URL cannot be used, or the certificates cannot be read.
    pub fn new(url: &str, ca_pem: Option<&[u8]>, prefix: &str, timeout: Duration) -> Result<Self> {
        install_crypto();
        #[expect(
            clippy::map_err_ignore,
            reason = "the error may quote the URL, password included"
        )]
        let info = url
            .into_connection_info()
            .map_err(|_| invalid_url("blitnoi.cache.redisUrl cannot be read as a Redis URL."))?;
        let (location, tls) = match info.addr() {
            ConnectionAddr::Tcp(host, port) => (format!("{host}:{port}"), false),
            ConnectionAddr::TcpTls { insecure: true, .. } => {
                return Err(invalid_url(
                    "blitnoi.cache.redisUrl may not turn off the verification of certificates.",
                ));
            }
            ConnectionAddr::TcpTls { host, port, .. } => (format!("{host}:{port}"), true),
            ConnectionAddr::Unix(path) => (path.display().to_string(), false),
            _ => ("redis".to_owned(), false),
        };
        let client = match ca_pem {
            Some(pem) if tls => Client::build_with_tls(
                info,
                TlsCertificates {
                    client_tls: None,
                    root_cert: Some(pem.to_vec()),
                },
            )
            .map_err(|error| CacheError {
                kind: ErrorKind::InvalidCa,
                message: error.to_string(),
            })?,
            #[expect(
                clippy::map_err_ignore,
                reason = "the error may quote the URL, password included"
            )]
            _ => Client::open(info).map_err(|_| {
                invalid_url("blitnoi.cache.redisUrl cannot be read as a Redis URL.")
            })?,
        };
        Ok(Self {
            client,
            connection: tokio::sync::Mutex::new(None),
            prefix: prefix.to_owned(),
            timeout,
            location,
            touched: Mutex::default(),
        })
    }

    /// The server's host and port, or its socket: never its password.
    pub fn location(&self) -> &str {
        &self.location
    }

    #[expect(
        clippy::significant_drop_tightening,
        reason = "the lock is held while connecting, so that concurrent first calls make one connection manager, not one each"
    )]
    async fn connection(&self) -> redis::RedisResult<ConnectionManager> {
        let mut connection = self.connection.lock().await;
        if let Some(manager) = connection.as_ref() {
            return Ok(manager.clone());
        }
        let config = ConnectionManagerConfig::new()
            .set_connection_timeout(Some(self.timeout))
            .set_response_timeout(Some(self.timeout))
            .set_number_of_retries(1);
        let manager = self
            .client
            .get_connection_manager_with_config(config)
            .await?;
        *connection = Some(manager.clone());
        Ok(manager)
    }

    fn run<T, F, Fut>(&self, operation: F) -> Result<T>
    where
        F: FnOnce(ConnectionManager) -> Fut + Send,
        Fut: Future<Output = redis::RedisResult<T>> + Send,
        T: Send,
    {
        let timeout = self.timeout;
        blitnoi_storage::block_on(async move {
            let attempt = async {
                let connection = self.connection().await?;
                operation(connection).await
            };
            tokio::time::timeout(timeout, attempt).await.map_or_else(
                |_| Err(timed_out(timeout)),
                |result| result.map_err(|error| failure(&error, timeout)),
            )
        })
    }

    fn should_touch(&self, function: &str, key: &str) -> bool {
        let now = Instant::now();
        let name = format!("{function}:{key}");
        let mut touched = self.touched.lock().unwrap_or_else(PoisonError::into_inner);
        if touched
            .get(&name)
            .is_some_and(|last| now.duration_since(*last) < TOUCH_INTERVAL)
        {
            return false;
        }
        if touched.len() >= TOUCHED_LIMIT {
            touched.clear();
        }
        touched.insert(name, now);
        true
    }

    /// An entry of `function`, whose key holds the namespace.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn fetch(&self, function: &str, key: &str) -> Result<Fetched> {
        let touch = if self.should_touch(function, key) {
            "1"
        } else {
            "0"
        };
        let prefix = self.prefix.as_str();
        let (value, ttl_left_ms, namespace, own): (Option<Vec<u8>>, i64, String, String) = self
            .run(|mut connection| async move {
                let mut invocation = FETCH.prepare_invoke();
                invocation.arg(prefix).arg(function).arg(key).arg(touch);
                invocation.invoke_async(&mut connection).await
            })?;
        Ok(Fetched {
            value,
            ttl_left_ms,
            generations: (namespace, own),
        })
    }

    /// Writes an entry, which expires after `ttl`, under the generations it
    /// was computed under, then trims the function's entries to
    /// `max_entries`, the least recently used first out.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn store(
        &self,
        function: &str,
        key: &str,
        value: &[u8],
        ttl: Option<Duration>,
        max_entries: Option<u64>,
        generations: Option<(&str, &str)>,
    ) -> Result<()> {
        let ttl_ms = ttl.map_or(0, |ttl| {
            u64::try_from(ttl.as_millis()).unwrap_or(u64::MAX).max(1)
        });
        let limit = max_entries.unwrap_or(0);
        let (namespace, own) = generations.unwrap_or(("", ""));
        let prefix = self.prefix.as_str();
        self.run(|mut connection| async move {
            let mut invocation = STORE.prepare_invoke();
            invocation
                .arg(prefix)
                .arg(function)
                .arg(key)
                .arg(value)
                .arg(ttl_ms)
                .arg(limit)
                .arg(namespace)
                .arg(own);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|_| ())
        })
    }

    /// Deletes an entry.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn delete(&self, function: &str, key: &str) -> Result<()> {
        let prefix = self.prefix.as_str();
        self.run(|mut connection| async move {
            let mut invocation = DELETE.prepare_invoke();
            invocation.arg(prefix).arg(function).arg(key);
            invocation
                .invoke_async::<i64>(&mut connection)
                .await
                .map(|_| ())
        })
    }

    /// Clears a function's entries; returns how many it deleted.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn clear(&self, function: &str) -> Result<u64> {
        self.clear_function(function)
    }

    /// Clears every entry of the namespace, and only those; returns how many
    /// it deleted.
    ///
    /// # Errors
    ///
    /// When the store fails or does not answer in time.
    pub fn clear_all(&self) -> Result<u64> {
        self.clear_function("")
    }

    fn clear_function(&self, function: &str) -> Result<u64> {
        let prefix = self.prefix.as_str();
        self.run(|mut connection| async move {
            let mut invocation = CLEAR.prepare_invoke();
            invocation.arg(prefix).arg(function);
            invocation.invoke_async(&mut connection).await
        })
    }

    /// Whether the server answers.
    ///
    /// # Errors
    ///
    /// When it cannot be reached, refuses the credentials or the
    /// certificate, or does not answer in time.
    pub fn ping(&self) -> Result<()> {
        self.run(|mut connection| async move {
            redis::cmd("PING")
                .query_async::<String>(&mut connection)
                .await
                .map(|_| ())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn open(url: &str) -> Result<RedisStore> {
        RedisStore::new(url, None, "blitnoi:tests:1", Duration::from_millis(300))
    }

    fn refusal(url: &str) -> ErrorKind {
        match open(url) {
            Ok(_) => panic!("{url} was accepted"),
            Err(error) => error.kind,
        }
    }

    #[test]
    fn locations_name_the_server_without_its_password() {
        let store = open("redis://app:secret@cache.internal:6380/0").unwrap();
        assert_eq!(store.location(), "cache.internal:6380");
        assert_eq!(
            open("unix:///run/redis.sock").unwrap().location(),
            "/run/redis.sock"
        );
    }

    #[test]
    fn verification_cannot_be_turned_off() {
        assert_eq!(
            refusal("rediss://cache.internal/#insecure"),
            ErrorKind::InvalidUrl
        );
    }

    #[test]
    fn other_urls_are_refused() {
        assert_eq!(refusal("http://cache.internal"), ErrorKind::InvalidUrl);
    }

    #[test]
    #[cfg_attr(
        miri,
        ignore = "measures wall-clock time, which Miri slows a hundredfold"
    )]
    fn unreachable_servers_fail_in_time() {
        let store = open("redis://127.0.0.1:1/0").unwrap();
        let started = Instant::now();
        let error = store.ping().unwrap_err();
        assert!(matches!(
            error.kind,
            ErrorKind::Unavailable | ErrorKind::Timeout
        ));
        assert!(started.elapsed() < Duration::from_secs(2));
    }
}
