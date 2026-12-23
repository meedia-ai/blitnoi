# Functional specification: a shared store for `st.cache_data` (Redis, object storage and custom backends)

| | |
|---|---|
| Source request | [streamlit/streamlit#5849](https://github.com/streamlit/streamlit/issues/5849), "Bring your own Redis cache" |
| Related requests | [#1546](https://github.com/streamlit/streamlit/issues/1546) (Memcached as a cache backend), [#5965](https://github.com/streamlit/streamlit/issues/5965) (external cache for Kubernetes pods, closed as a duplicate), [#16907](https://github.com/streamlit/streamlit/issues/16907) (deprecate `persist` in favor of configurable cache storage), [PR #14902](https://github.com/streamlit/streamlit/pull/14902) (spec: custom storage API for `st.App`), [PR #6052](https://github.com/streamlit/streamlit/pull/6052) (the cache storage abstraction, merged 2023-03-02) |
| Status | Delivered on 2026-09-15 ([Shared cache](../shared-cache.md)) |
| Date | 2026-09-12, revised 2026-09-14: an object storage backend, and a storage layer in Rust (the `redis` crate and Apache OpenDAL) |
| Baseline | Streamlit 1.69.0 (Python API and `streamlit.runtime.caching` as installed in `.venv`) |
| Written against | The Streamlit release of that date, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

People run several copies (replicas) of the same app behind a load balancer,
on Kubernetes, ECS or their own platform. Today each replica has its own
`st.cache_data` cache, held in its own memory. So:

- a value computed on one replica is computed again on every other one;
- every restart, deploy or scale-down empties the cache.

These teams already run a Redis server that all replicas can reach. They
want the cache to live there.

Blitnoï adds an **optional shared store for `st.cache_data`**. It is chosen
by configuration, not in the script:

- a built-in **Redis** backend;
- a built-in **object storage** backend: S3 and the stores compatible with
  it (MinIO, Ceph), Google Cloud Storage and Azure Blob Storage, for
  entries that must outlive every replica and are worth a slower hit;
- a **custom** backend, written against the same storage interface that
  Streamlit already defines internally (`CacheStorageManager` /
  `CacheStorage`).

With a shared store:

- a value computed by one replica is a hit on every other replica;
- entries survive restarts;
- `ttl`, `max_entries` and `.clear()` apply to the whole store;
- if the store fails, the app keeps working with a local cache.

The built-in backends are written in Rust, in `crates/blitnoi-cache`: the
`redis` crate speaks to Redis, and Apache OpenDAL to the object stores.
Their requests run on the runtime Blitnoï already has, without the
interpreter lock.

Entries are pickles, and unpickling data from a shared store can run
arbitrary code. So entries are **signed**, and Blitnoï only unpickles
entries it can verify.

`st.cache_resource` and session-scoped caches stay in process memory.
Without the new options, Blitnoï behaves exactly as today, which is exactly
as Streamlit does.

---

## 2. Understanding the need

### 2.1 Demand signals

- **98 👍** on the opening post and 23 comments as of 2026-09-12. It is
  among the most supported caching requests. The two older duplicates add to
  it: #1546 (Memcached, 10 reactions, 2020) and #5965 (Kubernetes pods,
  2023).
- **The opening post** (quantoid, 2022-12-13) describes the case:
  - an internal PaaS on AWS auto-scales a dashboard service;
  - a request can go to any instance, so "users will often get a cache hit
    that's followed immediately by a miss";
  - the platform offers a shared Redis, and the user wants Streamlit to use
    it "as the cache, also using it to store session state";
  - Streamlit Community Cloud is not an option, for security reasons.
- **Maintainers agreed with the direction but have not shipped it:**
  - vdonato (2022-12-15): Streamlit wants the same thing "from a different
    angle of being able to aggressively spin down Streamlit servers".
  - vdonato (2023-04-16, 6 reactions): PR #6052 "abstracts our cache storage
    backend so that different implementations of it can be swapped out".
    For now, using it means maintaining a fork. The missing piece is a way
    to configure it from Python.
  - sfc-gh-jcarroll (2023-04-22): "we'll definitely support it". Until
    then, the guidance is **sticky sessions** (session affinity).
  - lukasmasuch (2026-04-23, PR #14902, still open) proposes
    `st.App(cache_storage_manager=...)`. The spec's feasibility table rates
    cache storage as extensible ("stores bytes, clean protocol") and session
    storage as not extensible ("stores non-serializable live objects").
  - lukasmasuch (2026-09-09, #16907) proposes to deprecate `persist="disk"`
    in favor of a configurable storage backend. The reasons given: disk
    persistence ignores `ttl` (#4859), its location cannot be changed
    (#3018), and "it doesn't scale to multi-instance deployments".
- **The most endorsed comments ask for more than a cache:**
  - alexisdondon (2024-03-14, 17 reactions): guidelines, a Helm chart and
    ingress examples for scaling apps on Kubernetes.
  - quantoid (2023-06-06, 15 reactions): keep a user's session state
    across sessions, keyed by an identity header from an authenticating
    proxy.
- **The rest of the thread is "+1"s from Kubernetes, ECS and serverless
  users** (2024 to 2026). TerraX3000 (2024-08-15) points to deploys
  ("maintaining state … during app server swaps when deploying updates").
  ThermodynamicBeta (2024-12-03) writes: "Streamlit on k8s replicas is
  fraught with bugs".
- **Requests next to this one** (counted on 2026-09-14):
  - #3018, "Configurable location for persistent cache", open since
    2021-03-25, 22 👍;
  - PR #16293, "[spec] Memory-bounded caching" (`max_size`,
    `server.maxCachedDataSize`), open since 2026-08-02;
  - #14558, "No way to inspect cache size", open;
  - the forum thread "How to use your own Redis cache" (2022), 3,378 views.
  - No issue asks for a cache in S3 or Google Cloud Storage. The object
    storage backend (G7) answers #16907's "configurable storage", not a
    request of its own.
- **Workarounds in use:**
  - sticky sessions, the maintainers' advice;
  - forking Streamlit to plug a custom `CacheStorageManager` into
    `RuntimeConfig`;
  - #1546 links a fork with a Memcached backend.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Platform engineer / SRE** running N replicas behind a load balancer (Kubernetes, ECS, an internal PaaS) | One cache for all replicas. Cache contents that survive rolling deploys and scale-down. Use of the managed Redis the platform already offers, with its authentication and TLS. Configuration through the environment, with no change to app code. |
| **App developer** with expensive loaders (SQL queries, API calls, model outputs) | Pay for a computation once per app, not once per replica. Keep using `@st.cache_data` unchanged, and keep the same script working on a laptop with no Redis. |
| **End user** of the app | No long spinner on a page another user has already loaded, and no cold cache after each deploy. |
| **Security reviewer** | Assurance that sharing a store does not let someone who can write to it run code in the app, and that credentials stay out of logs and command lines. |

### 2.3 Needs derived from the discussion

- **N1. One cache for all replicas.** After a miss on one replica computes a
  value, a call with the same arguments on any other replica is a hit.
- **N2. Survival across restarts and deploys.** Entries outlive the process.
  This covers restarts, rolling deploys, scale-down to zero and back.
- **N3. Bring your own store.** Use a Redis the operator already runs
  (managed or self-hosted), with authentication and TLS.
- **N4. A deployment setting, not a code change.** The same script runs
  unchanged with a local cache in development and a shared one in
  production. #16907 says the same: storage is "really a deployment/storage
  concern", not a per-function flag.
- **N5. Other stores too.** Memcached (#1546), S3 and disk (#16907), or
  whatever a platform offers. This calls for a generic interface, ideally
  the one Streamlit already has, so that adapters written for Streamlit
  work on Blitnoï.
- **N6. Fail soft.** If the shared store is down or slow, the app keeps
  working with a local cache. A cache outage must not become an app outage.
- **N7. Same caching semantics.** Hits, misses, `ttl`, `max_entries`,
  `.clear()`, the replay of elements shown inside a cached function, and
  background refresh keep the meaning they have today. They now hold for the
  whole store.
- **N8. Less memory per replica.** This is mentioned indirectly (spinning
  servers down). It is met only in part: a hit still unpickles the value
  into the replica's memory. What moves out of the replica is the stored
  copy of every entry (§7).

Interpretations considered and **rejected**:

- **Session state in Redis** (the opening post, and quantoid's 2023 comment
  about restoring a user's state from last week). Out of scope:
  - Session state holds live objects: widget values, callbacks, and objects
    that often cannot be pickled. Streamlit only checks picklability behind
    `runner.enforceSerializableSessionState`.
  - A session is bound to its WebSocket connection, and so to one replica.
  - PR #14902 rates session storage "❌ not extensible" for the same reasons.

  This needs its own specification (§9, Q9).
- **Sharing `st.cache_resource`.** Rejected in FR-5: its values are live,
  shared objects, not copies.
- **"Stateless" replicas behind a non-sticky load balancer.** This feature
  alone does not make them possible, and the spec must not suggest it does.
  Several things stay per process:
  - sessions and their WebSockets;
  - media files (`/media/...` URLs of `st.image`, `st.audio`,
    `st.download_button`);
  - uploaded files.

  Sticky sessions remain required. The documentation says so (D-2).
- **Removing or deprecating `persist="disk"`.** Rejected: a valid
  Streamlit script may use it, so it keeps working. With a shared
  store it is simply no longer needed (FR-9).

### 2.4 What Streamlit and Blitnoï do today

**Streamlit** (verified in `streamlit/runtime/caching/` and
`streamlit/web/`):

| Aspect | Behavior |
|---|---|
| Storage abstraction | `storage/cache_storage_protocol.py` defines `CacheStorageManager` (`create(context)`, optional `clear_all()`, `check_context(context)`), `CacheStorage` (`has`, `get`, `set`, `delete`, `clear`, optional `close`, all on `bytes`) and `CacheStorageContext` (`function_key`, `function_display_name`, `ttl_seconds`, `max_entries`, `persist`). There is one storage per decorated function, and `ttl`/`max_entries` apply to the whole storage, not per key. |
| Default backend | `LocalDiskCacheStorageManager` wraps each `LocalDiskCacheStorage` in an `InMemoryCacheStorageWrapper`: an LRU + TTL cache of pickled bytes, backed by files when `persist="disk"`. |
| Pluggability | **Not public.** `web/cache_storage_manager_config.create_default_cache_storage_manager()` always returns `LocalDiskCacheStorageManager()`. It is called by `web/server/server.py`, by `st.App` (`web/server/starlette/starlette_app.py`) and by `streamlit cache clear`. The manager reaches the runtime through the internal `RuntimeConfig.cache_storage_manager`. No config option selects it, and `st.App.__init__` has no parameter for it (its parameters are `script_path`, `secrets`, `lifespan`, `routes`, `middleware`, `on_script_error`, `exception_handlers`, `debug`). Without a runtime, `get_storage_manager()` falls back to `MemoryCacheStorageManager`, which `AppTest` also uses. |
| Scope | `st.cache_data` only. `st.cache_resource` has no storage abstraction. |
| Entry format | `pickle.dumps(CachedResult(value, messages, main_id, sidebar_id, stored_at))`. `stored_at` comes from `TTLCACHE_TIMER` (a monotonic clock) and is set only in background mode. |
| `persist="disk"` | Files at `~/.streamlit/cache/<function_key>-<value_key>.memo`. `ttl` is ignored, with a warning at decoration. `refresh_mode="background"` together with `persist` is rejected. |
| Storage errors | A `CacheStorageError` from `get` becomes a `CacheError` that reaches the app: `cache_utils` only catches `CacheKeyNotFoundError`. A `CacheStorageError` from `set` is not caught by `except (CacheError, RuntimeError)` and reaches the app as it is. Streamlit has no fail-soft behavior. |
| Metrics | `/_stcore/metrics` reports, for `st_cache_data`, the size of each pickled entry held **in the in-memory layer** only. |
| Unknown config options | A `config.toml` option Streamlit does not know is logged (`"<key>" is not a valid config option. If you previously had this config option set, it may have been removed.`) and otherwise ignored. |

**Blitnoï today** (verified in `python/blitnoi/_caching.py`,
`crates/blitnoi-cache`, `python/blitnoi/_config.py`, `python/blitnoi/cli.py`):

| Aspect | Behavior |
|---|---|
| Where caching lives | Entirely in Python (`_caching.py`). `crates/blitnoi-cache` is a placeholder: a four-line doc comment and no dependencies. The README lists a Rust "Cache store" under *Planned*. |
| Storage abstraction | **None.** `_DataCache` keeps pickled `CachedResult` bytes in a `TTLCache` (LRU by reads and writes, expiry measured from the write). With `persist="disk"` it also writes to the same path and file names as Streamlit. `_ResourceCache` keeps live values in a `TTLCleanupCache` that calls `on_release`. |
| Entry format | `pickle.dumps(CachedResult(value, messages, main_id, sidebar_id, stored_at))`, where `CachedResult` is Blitnoï's own class. Recorded elements hold `_blitnoi.Delta` objects, which pickle as their encoded protobuf (`Delta.__reduce__` → `blitnoi._blitnoi.delta_from_bytes`), and hold media bytes. Blitnoï and Streamlit cannot read each other's entries. |
| Replay across processes | Container ids are `str(id(dg))`, which differ between processes. But `_replay` maps the stored `main_id`/`sidebar_id` to the current `main_dg`/`sidebar_dg`, and the other ids only label containers made inside the function. So **an entry written by one process replays correctly in another**. Nothing needs to change here. |
| Keys | Function key: blake2b over `(module, qualname)` and the function's source. Value key: blake2b over the hashed arguments. Both are the same in every process for the usual argument types. File objects (hashed with their `mtime`) and mocks (hashed by `id`) are exceptions. `runner.cacheHashSeed` is declared but unused: the sampling seed is the constant 0, so all replicas agree. |
| Clocks | `stored_at` and every expiry use `time.monotonic`. Its values cannot be compared between processes or across restarts. |
| Concurrency | One `threading.Lock` per key and per process ("computed once, whatever the number of sessions"). There is no coordination between processes. |
| Errors | A disk read `OSError` becomes a `CacheError` that reaches the app. Unpickling catches only `pickle.UnpicklingError`: an `AttributeError` or `ModuleNotFoundError` from an out-of-date pickle reaches the app too. A **write** failure (`CacheError`) is reported as `UnserializableReturnValueError` ("Cannot serialize the return value…"), which is wrong for an I/O failure, and is a parity bug: Streamlit lets `CacheStorageError("Unable to write to cache")` reach the app (C-1). |
| Clearing | `func.clear()` and `func.clear(*args)` clear memory and the matching files. `st.cache_data.clear()` clears every cache and deletes `~/.streamlit/cache`. Blitnoï has no `cache clear` command: `blitnoi` has a single `run` subcommand. |
| Metrics | `memory_stats()` reports the length of each in-memory pickle. The README lists this under "Things that differ". |
| Configuration | Two-level `section.option` names. Nested TOML tables are accepted only under `theme`. Unknown options get Streamlit's warning. *Sensitive* options come only from files and environment variables, never from flags. A value `"env:NAME"` reads an environment variable. |
| `st.App` | Same parameters as Streamlit's. |

---

## 3. Goals and non-goals

### Goals

- **G1.** Let an operator back every global-scope `st.cache_data` cache of an
  app with one shared store, chosen by configuration, with no change to the
  script.
- **G2.** Ship a built-in Redis backend with authentication, TLS and
  namespacing.
- **G3.** Accept custom backends written against Streamlit's
  `CacheStorageManager` / `CacheStorage` interface.
- **G4.** Keep the caching semantics of §2.4 (hits, `ttl`, `max_entries`,
  `.clear()`, replay, background refresh), applied to the whole store.
- **G5.** Fail soft when the store is unavailable, and never unpickle an
  entry Blitnoï did not write.
- **G6.** Keep every valid Streamlit script behaving exactly as on
  Streamlit when the feature is not configured.
- **G7.** Ship a built-in object storage backend (S3 and S3-compatible
  stores, Google Cloud Storage, Azure Blob Storage), for caches that must
  survive the loss of every replica (§4.11).

### Non-goals

- Shared or persistent **session state** (§2.3; §9, Q9).
- Sharing **`st.cache_resource`** values (FR-5).
- Shared storage for **media files and uploads** (PR #14902 covers them for
  Streamlit). The [object storage specification](speci_issue_10827.md)
  covers the files an app receives and serves. Sticky sessions stay required.
- Making replicas stateless or removing the need for sticky sessions.
- **Encryption at rest** of cache values (§9, Q8). Values are signed, not
  encrypted.
- Deprecating `persist="disk"`.
- Redis Cluster and Sentinel topologies in the first delivery (§7, §9, Q2).
- Caching across different apps on purpose. Each app has its own namespace,
  and two apps share entries only if they are given the same one.

---

## 4. Functional requirements

### 4.1 Configuration

**FR-1. Options.** The following options are new. All are Blitnoï
extensions. Following the extensions policy (K-1), they are named
`blitnoi.cache.<option>`, with camelCase option names, and are written in a
`[blitnoi.cache]` table of `config.toml` (§9, Q1). The configuration loader
accepts `[blitnoi.<section>]` tables, as it already accepts the `theme`
subsections.

- Each option is also set by its environment variable, derived from its
  name exactly as for Streamlit's options (K-3): `blitnoi.cache.backend` is
  set by `STREAMLIT_BLITNOI_CACHE_BACKEND`.
- Unless it is marked *sensitive*, each option is also set by a
  `blitnoi run` flag: `--blitnoi.cache.backend=redis`. Sensitive options
  cannot be set by a flag, nor through `App.run(config=...)`, as Blitnoï
  already enforces for Streamlit's sensitive options (K-3, FR-21).
- Values may use the `"env:NAME"` form.
- Every default reproduces today's behavior (K-4, P-2): with no
  `blitnoi.cache.*` option set, the cache is the process-local one of §2.4.

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.cache.backend` | `STREAMLIT_BLITNOI_CACHE_BACKEND` | `str` | `"memory"` | `"memory"`: today's behavior. `"redis"`: the built-in Redis backend. `"objectstore"`: the built-in object storage backend (§4.11). `"custom"`: the manager named by `blitnoi.cache.storageManager`. |
| `blitnoi.cache.storageManager` | `STREAMLIT_BLITNOI_CACHE_STORAGE_MANAGER` | `str` | `""` | For `"custom"`: `"package.module:factory"`, a callable with no arguments that returns a `CacheStorageManager` (FR-24). |
| `blitnoi.cache.redisUrl` | `STREAMLIT_BLITNOI_CACHE_REDIS_URL` | `str`, *sensitive* | `""` | `redis://[user:password@]host[:port][/db]`, `rediss://…` (TLS) or `unix:///path/to/socket[?db=n]`. |
| `blitnoi.cache.redisCaFile` | `STREAMLIT_BLITNOI_CACHE_REDIS_CA_FILE` | `str` | `""` | PEM file of the certificate authorities that `rediss://` trusts. Empty means the system's trust store. |
| `blitnoi.cache.objectStoreUrl` | `STREAMLIT_BLITNOI_CACHE_OBJECT_STORE_URL` | `str` | `""` | For `"objectstore"`: `s3://bucket[/prefix]`, `gs://bucket[/prefix]` or `azblob://container[/prefix]`, with the query parameters of FR-27. Credentials never go here (FR-27). |
| `blitnoi.cache.namespace` | `STREAMLIT_BLITNOI_CACHE_NAMESPACE` | `str` | `""` | The app's namespace in the store (FR-7). Required when the store is shared. |
| `blitnoi.cache.signingKey` | `STREAMLIT_BLITNOI_CACHE_SIGNING_KEY` | `str`, *sensitive* | `""` | Secret used to sign and verify entries (FR-19). |
| `blitnoi.cache.allowUnsignedEntries` | `STREAMLIT_BLITNOI_CACHE_ALLOW_UNSIGNED_ENTRIES` | `bool` | `false` | Turns signing off, for stores that only trusted clients can write to. |
| `blitnoi.cache.timeout` | `STREAMLIT_BLITNOI_CACHE_TIMEOUT` | `float`, seconds | `2.0` | Time limit for connecting and for each store operation. |
| `blitnoi.cache.retryInterval` | `STREAMLIT_BLITNOI_CACHE_RETRY_INTERVAL` | `float`, seconds | `30.0` | How long the store is bypassed after it fails (FR-17). |
| `blitnoi.cache.localTtl` | `STREAMLIT_BLITNOI_CACHE_LOCAL_TTL` | `float`, seconds | `0.0` | Lifetime of a local copy of each entry read from or written to the store (FR-13). `0` means no local copy. |
| `blitnoi.cache.exclude` | `STREAMLIT_BLITNOI_CACHE_EXCLUDE` | `list[str]` | `[]` | Cached functions kept in process memory, by display name (`module.qualname`, for example `"__main__.load_user_data"`). `*` matches any characters. |

Example, for a Kubernetes deployment whose secrets arrive as environment
variables:

```toml
# .streamlit/config.toml
[blitnoi.cache]
backend = "redis"
redisUrl = "env:REDIS_URL"          # rediss://app:****@cache.internal:6380/0
namespace = "sales-dashboard"
signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"
exclude = ["__main__.load_user_profile"]
```

The same deployment can be configured through the environment alone, for
example `STREAMLIT_BLITNOI_CACHE_BACKEND=redis` and
`STREAMLIT_BLITNOI_CACHE_REDIS_URL=rediss://…`.

The script does not change:

```python
import blitnoi as bn


@bn.cache_data(ttl="1h", max_entries=100)
def load_sales(region: str):
    return run_expensive_query(region)  # computed once for all replicas


bn.dataframe(load_sales(bn.selectbox("Region", ["EU", "US"])))
```

**FR-2. `st.App` parameter.** `blitnoi.starlette.App` (and `st.App`) accepts
a new keyword-only parameter, `cache_storage_manager`, placed last. It is
`None` by default, or a `CacheStorageManager`. Its name follows Streamlit's
proposal (PR #14902, A-4). When given, it takes precedence over the
`blitnoi.cache.*` options, and Blitnoï logs once which one is used.

- The parameter follows A-1: keyword-only, after all of Streamlit's
  parameters, and with a default (`None`) that reproduces Streamlit.
- The signature parity check lists it in its allowlist for `App` (A-6),
  and its docstring marks it as a "Blitnoï extension".
- On Streamlit it fails with `TypeError` (A-7, C-3).
- See C-7 for how this parameter relates to the extensions policy.

```python
from blitnoi.starlette import App
from blitnoi.ext.cache_storage import RedisCacheStorageManager

app = App(
    "app.py",
    cache_storage_manager=RedisCacheStorageManager(
        url=os.environ["REDIS_URL"],
        namespace="sales-dashboard",
        signing_key=os.environ["BLITNOI_CACHE_SIGNING_KEY"],
    ),
)
```

**FR-3. Precedence.** The storage is resolved once, when the server starts.
The order is: the `st.App` parameter, then `blitnoi.cache.backend`, then the
default `"memory"`. `st.set_option` cannot change these options while the
app runs: they are not scriptable.

### 4.2 What goes to the shared store

**FR-4. Eligible caches.** Only **global-scope `st.cache_data`** caches use
the shared store. This includes the query caches of `st.connection` (SQL,
Snowflake), which are built on `st.cache_data`. Each function has one
storage, created from a `CacheStorageContext` with its function key, display
name, hard TTL, `max_entries` and `persist`, as in Streamlit.

**FR-5. Always local.** The following stay in process memory, exactly as
today, whatever the configuration:

- **`st.cache_resource`.** Its contract is to return *the same object* to
  every caller: connections, clients, models, locks. Callers see each
  other's mutations, and `validate` and `on_release` act on that live
  object. Such values often cannot be pickled, and a copy per replica would
  break identity and `on_release`. Streamlit's storage interface also covers
  `st.cache_data` only.
- **`scope="session"` caches.** A session lives in one process, and its
  cache is dropped when the session ends. Sharing it would bring no hit and
  would leak entries.
- **Functions matched by `blitnoi.cache.exclude`.**

**FR-6. Mixed deployments.** Replicas that share a namespace but disagree on
the storage (some `"memory"`, some `"redis"`) keep working. Only the
replicas that use the store share entries.

### 4.3 Keys, namespaces and versions

**FR-7. Key layout.** An entry's key in the store is made of:

- the literal prefix `blitnoi:`;
- the namespace;
- the entry format version;
- the function key and the value key, computed exactly as today (§2.4).

Two apps with different namespaces never see each other's entries, even for
identical function sources. The namespace must match
`[A-Za-z0-9._-]{1,64}`. It is required with `"redis"` and `"custom"`:
Blitnoï cannot derive a safe default, because replicas of different apps
often run the same path (`/app/app.py`) (§9, Q3).

**FR-8. Code and library changes.**

- Changing a cached function's source changes its function key, so the new
  code never reads the old code's entries. This is what Streamlit already
  does.
- Changes outside the function (a helper it calls, a data file, a library
  upgrade) do not change the key. The documentation tells operators to put
  a version in the namespace (`sales-dashboard-v42`) when such a change must
  empty the cache (D-3).
- An entry of the shared store that cannot be read (unknown format
  version, a missing module or attribute while unpickling, any exception
  from `pickle.loads`) is treated as a **miss**. In `"memory"` mode,
  unreadable entries behave as today (C-1). The function runs, and the new value replaces the
  entry. This is logged at debug level. It is never shown in the app.

### 4.4 Value semantics

**FR-9. Same results as the local cache.**

- A hit returns a fresh unpickled copy of the value, and replays the
  elements the function showed, including media files. A background-mode
  cache does not replay them, as today.
- A miss runs the function with the spinner, as today.
- `hash_funcs`, `show_spinner`, `show_time` and unhashable-argument errors
  are unchanged.
- An unpicklable return value still raises `UnserializableReturnValueError`
  with Streamlit's message.
- `persist="disk"` on a function that uses the shared store:
  - the entry goes to the shared store, which already outlives the process,
    and no local file is written;
  - `ttl` is still ignored, with the same warning as today, so the entry
    never expires;
  - `refresh_mode="background"` with `persist` is still rejected with
    Streamlit's error.

**FR-10. `ttl`.** An entry expires `ttl` seconds after it was written, on
every replica. For background caches, it expires after `ttl ×
runner.cacheBackgroundRefreshTTLMultiplier`. Reading an entry does not
extend its life, as today. `ttl=None` means no expiry.

**FR-11. `max_entries`.**

- The limit applies to the function's entries **in the namespace**, across
  all replicas, and not per replica.
- When a write goes over the limit, the least recently used entries of that
  function are removed, as the local cache does.
- The limit is enforced after each write. With concurrent writers, it may
  be exceeded by at most the number of writes in flight, for the duration of
  those writes.
- The store may also drop entries on its own (Redis `maxmemory` eviction).
  A dropped entry is a miss, never an error.

**FR-12. Background refresh.**

- Whether an entry is stale depends on the time since it was written,
  measured in a way that does not depend on any one replica's clock. It
  must tolerate clock differences between hosts of up to one second.
- The replica that reads a stale entry refreshes it, as today. Two replicas
  may refresh the same key at the same time. The last write wins, and both
  values are valid.
- A refresh started before a `.clear()` of that function or key, on any
  replica, never writes its result back (FR-15).

**FR-13. Local copy (`blitnoi.cache.localTtl`).**

- When the option is greater than 0, each replica keeps the pickled bytes it
  reads or writes for at most that many seconds, within the function's
  `max_entries`.
- Hits on the local copy do not reach the store.
- Consequence, which the documentation states: a `.clear()` on another
  replica, or an entry written there, can be missed for up to
  `blitnoi.cache.localTtl` seconds.
- With `0`, the default, every read goes to the store.

**FR-14. Concurrent misses.**

- Within a replica, one computation per key at a time, as today.
- Between replicas there is no lock in the first delivery: two replicas
  that miss the same key at the same time both compute it, and the last
  write wins (§9, Q5).

### 4.5 Clearing

**FR-15. Clear operations apply to the whole namespace, on every replica.**

| Call | Effect |
|---|---|
| `f.clear(*args, **kwargs)` | Removes that call from the store and from this replica's memory, including known language variants. |
| `f.clear()` | Removes every entry of `f` in the namespace. |
| `st.cache_data.clear()` | Removes every `st.cache_data` entry in the namespace. It also clears local memory and recognized files in the local cache folder. It never touches other namespaces, or keys that Blitnoï did not write. |

Once the call returns, no replica gets a hit on a cleared entry. The one
exception is a replica that holds a local copy, for up to `blitnoi.cache.localTtl`
(FR-13). Values being computed or refreshed on any replica when the clear
happens are not written back where a later read would find them.

A clear while the store is unreachable is covered by FR-17.

**FR-16. Command line.** The command `blitnoi cache clear [script.py]`
removes cache files in the configured folder, by default `~/.streamlit/cache`.
It preserves the directory and unrelated files
([persistent cache](speci_issue_3018.md), FR-4).
When the configuration selects a shared store, it also removes every entry
of the namespace, and prints how many it removed.

`cache` is a Streamlit CLI command, so the subcommand keeps Streamlit's
meaning (A-8) of clearing the cache the configuration uses. With the
default local folder and no shared store, the command stays silent.

### 4.6 Failures of the store

**FR-17. Fail soft.** No error of the store ever reaches the app's page.

- **Read error or timeout** (`blitnoi.cache.timeout`): the call is a miss. The
  function runs, and its value is returned.
- **Write error or timeout:** the value is still returned. Unlike today,
  the error is not reported as `UnserializableReturnValueError`: that error
  stays reserved for values that cannot be pickled. This applies to the
  shared store only. The mislabeled disk write error of `"memory"` mode is
  a separate parity bug (C-1).
- **Degraded mode:**
  - after 3 consecutive failures, the replica stops using the store for
    `blitnoi.cache.retryInterval` seconds;
  - meanwhile, eligible caches use a process-local cache, with the same
    `ttl` and `max_entries`;
  - after the interval, one operation probes the store, and on success the
    replica uses the store again.
- **Logs:** one `WARNING` when a replica enters degraded mode and one `INFO`
  when it leaves, not one line per failed call. The messages name the store
  by host and port, never with credentials:

  ```
  Shared cache at cache.internal:6380 is unavailable (TimeoutError: timed out after 2.0 s). Using a local cache for the next 30 s.
  Shared cache at cache.internal:6380 is available again.
  ```
- **Clear during an outage:**
  - `f.clear()` or `st.cache_data.clear()` clears the local cache and
    records the clear;
  - the replica applies the recorded clears to the store before it uses
    the store again;
  - Blitnoï logs a `WARNING` saying that other replicas may serve cleared
    entries until then;
  - the call does not raise.
- **Startup:** if the store cannot be reached at startup, the server starts
  in degraded mode and logs an `ERROR`. The health endpoint
  (`/_stcore/health`) is not affected (§9, Q6).
- **Custom backends:** exceptions from `CacheStorage.get`, `has`, `set`,
  `delete` or `clear` are handled as above.
  `CacheStorageKeyNotFoundError` is a miss, not a failure. Exceptions from
  `CacheStorageManager.check_context` still reach the app when the function
  is decorated, as in Streamlit.

**FR-18. Resource use.**

- Each replica keeps a bounded pool of connections to the store, shared by
  its sessions and threads. This includes free-threaded Python, where
  several scripts run at once.
- A store operation never holds the interpreter lock while it waits on the
  network.

### 4.7 Security

**FR-19. Signed entries.**

- With a shared store, each entry is stored with a signature: HMAC-SHA256
  over the entry format version, the full key and the pickled bytes, with
  `blitnoi.cache.signingKey`.
- On read, the signature is checked **before** `pickle.loads`. An entry
  that is unsigned, or whose signature does not match, is never unpickled.
  It is treated as a miss and overwritten by the next write.
- Blitnoï logs one `WARNING` per function and per server process:

  ```
  Ignored an entry of the shared cache for __main__.load_sales whose signature does not match. Check that every replica uses the same blitnoi.cache.signingKey, and who can write to the store.
  ```
- The key must be at least 32 characters. All replicas of a namespace must
  share it.
- Rotation: if `blitnoi.cache.signingKey` holds several keys separated by
  commas, Blitnoï signs with the first and accepts any of them (§9, Q7).
- Signing is required unless `blitnoi.cache.allowUnsignedEntries = true`. The
  documentation explains the risk of that setting: anyone who can write to
  the store can run code in every replica.

**FR-20. Transport and authentication.**

- `rediss://` uses TLS and verifies the server certificate and host name
  against `blitnoi.cache.redisCaFile` or the system's trust store. There is
  no option to turn verification off.
- A user name and password in the URL use Redis `AUTH` (ACL users included).
- If `redis://` (no TLS) is used with a password to a host that is not a
  loopback address or a Unix socket, Blitnoï logs a `WARNING` at startup.

**FR-21. Secrets.**

- `blitnoi.cache.redisUrl` and `blitnoi.cache.signingKey` are *sensitive*: they
  come only from config files and environment variables, never from flags,
  as other sensitive options already do.
- They never appear in logs, error messages, `/_stcore/metrics` or
  `blitnoi cache clear` output. A URL is shown with its password replaced by
  `****`.
- `st.get_option` still returns them to the script, as it does for any
  option.

**FR-22. Values are readable.** Signing prevents tampering, not reading:
anyone who can read the store can read the cached values. This is stated
in the documentation (D-4). Encryption is left open (§9, Q8).

### 4.8 Validation and errors

**FR-23. Configuration errors stop the server at startup** (`blitnoi run`
exits with status 1; `st.App` raises during its lifespan startup). They are
raised as `StreamlitAPIException` with a stable `error_id` in the existing
kebab-case convention (A-9). The messages name the `blitnoi.cache.*`
options and never suggest that Streamlit has them:

| Condition | Message | `error_id` |
|---|---|---|
| Unknown `blitnoi.cache.backend` | ``Invalid value for blitnoi.cache.backend: "<value>". Expected one of: "memory", "redis", "objectstore", "custom".`` | `cache-backend-invalid` |
| `"redis"` without a URL | `blitnoi.cache.backend is "redis" but blitnoi.cache.redisUrl is not set.` | `cache-redis-url-missing` |
| Wrong URL scheme or unparsable URL | ``blitnoi.cache.redisUrl must start with redis://, rediss:// or unix://, not "<scheme>".`` | `cache-redis-url-invalid` |
| `blitnoi.cache.redisCaFile` unreadable | `Cannot read blitnoi.cache.redisCaFile "<path>": <error>.` | `cache-redis-ca-file-invalid` |
| `"objectstore"` without a URL | `blitnoi.cache.backend is "objectstore" but blitnoi.cache.objectStoreUrl is not set.` | `cache-object-store-url-missing` |
| Wrong object store scheme or parameter | ``blitnoi.cache.objectStoreUrl must start with s3://, gs:// or azblob://, and take only the parameters endpoint, region and account, not "<value>".`` | `cache-object-store-url-invalid` |
| `"custom"` without a manager | `blitnoi.cache.backend is "custom" but blitnoi.cache.storageManager is not set.` | `cache-storage-manager-missing` |
| Manager import or call fails | `Cannot load blitnoi.cache.storageManager "<path>": <error>.` | `cache-storage-manager-import-failed` |
| Returned object has no `create` method | `blitnoi.cache.storageManager "<path>" must return an object with a create() method, not <type>.` | `cache-storage-manager-invalid` |
| Namespace missing | `blitnoi.cache.namespace must be set when the cache is shared: it keeps apart the apps that use the same store.` | `cache-namespace-missing` |
| Namespace malformed | `blitnoi.cache.namespace may only contain letters, digits, ".", "_" and "-", up to 64 characters.` | `cache-namespace-invalid` |
| Signing key missing | `blitnoi.cache.signingKey must be set when the cache is shared, so that blitnoi only unpickles entries it wrote. Set it to a random string of at least 32 characters, or set blitnoi.cache.allowUnsignedEntries to true if only trusted clients can write to the store.` | `cache-signing-key-missing` |
| Signing key too short | `blitnoi.cache.signingKey must be at least 32 characters long.` | `cache-signing-key-too-short` |
| Timeout or retry interval not positive | `blitnoi.cache.<option> must be a positive number of seconds, not <value>.` | `cache-duration-invalid` |
| `blitnoi.cache.localTtl` negative | `blitnoi.cache.localTtl must be 0 or a positive number of seconds, not <value>.` | `cache-duration-invalid` |
| `st.App(cache_storage_manager=x)` without `create` | `cache_storage_manager must be an object with a create() method, not <type>.` | `cache-storage-manager-invalid` |

When the storage is `"memory"`, these options are not validated, so a
leftover setting cannot stop a local run.

### 4.9 Custom backends

**FR-24. Interface.**

- A custom backend implements Streamlit's interface, with the same
  method names, signatures, threading notes and exception meanings (§2.4).
  Objects are checked by their methods, not by their class: an adapter
  written for Streamlit's interface works unchanged.
- The new public module `blitnoi.ext.cache_storage` (`bn.ext.cache_storage`
  with `import blitnoi as bn`) exports the names below. It lives under
  `blitnoi.ext`, as every new module does (A-2), and its docstrings mark
  them as "Blitnoï extension":
  - `CacheStorageManager`, `CacheStorage` and `CacheStorageContext`;
  - `CacheStorageError`, `CacheStorageKeyNotFoundError` and
    `InvalidCacheStorageContextError`;
  - `RedisCacheStorageManager` and `ObjectStoreCacheStorageManager`, the
    built-in backends. The first takes `url`, `namespace`, `signing_key`,
    `ca_file` and `timeout`, the second `url`, `namespace`, `signing_key`
    and `timeout`.
- A backend stores and returns opaque `bytes`. Blitnoï adds the namespace
  and format version to the key it passes, and the signature to the value.
  The backend needs to know about neither.
- `ttl_seconds` and `max_entries` from the context are the backend's to
  enforce. If a backend does not enforce them, Blitnoï still does not return
  expired entries: the entry carries its write time.
- `clear_all()` is optional. Without it, `st.cache_data.clear()` calls
  `clear()` on each known storage, as Streamlit does. `close()` is called
  when a storage is replaced (for example after a decorator's parameters
  change) and at shutdown.
- An exception class named `CacheStorageKeyNotFoundError` counts as a miss,
  whatever module defines it (§9, Q10).

```python
# my_cache.py: a Memcached backend (#1546), 30 lines with pymemcache
from blitnoi.ext.cache_storage import CacheStorageKeyNotFoundError


class MemcachedStorage:
    def __init__(self, client, context):
        self._client, self._context = client, context
        self._prefix = context.function_key

    def get(self, key):
        value = self._client.get(f"{self._prefix}:{key}")
        if value is None:
            raise CacheStorageKeyNotFoundError(key)
        return value

    def has(self, key):
        return self._client.get(f"{self._prefix}:{key}") is not None

    def set(self, key, value):
        ttl = self._context.ttl_seconds
        expire = 0 if ttl is None or ttl == float("inf") else int(ttl)
        self._client.set(f"{self._prefix}:{key}", value, expire=expire)

    def delete(self, key):
        self._client.delete(f"{self._prefix}:{key}")

    def clear(
        self,
    ): ...  # Memcached cannot list keys: keep a generation counter instead


class MemcachedManager:
    def __init__(self, client):
        self._client = client

    def create(self, context):
        return MemcachedStorage(self._client, context)

    def check_context(self, context):
        pass


def factory():
    from pymemcache.client.base import Client

    return MemcachedManager(Client("memcached:11211"))
```

```toml
[blitnoi.cache]
backend = "custom"
storageManager = "my_cache:factory"
namespace = "sales-dashboard"
signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"
```

### 4.10 Metrics and testing

**FR-25. `/_stcore/metrics`.**

- The `cache_memory_bytes` family keeps its meaning: for `st_cache_data`, it
  reports the entries held in this replica's memory. This covers the local
  copies of FR-13 and the local cache of degraded mode, as Streamlit's
  in-memory layer does. With a shared store and `blitnoi.cache.localTtl = 0`, it
  reports none. The documentation says so.
- When a shared store is configured, and only then, two families are added:
  - `blitnoi_cache_storage_requests_total{operation="get|set|delete|clear", result="hit|miss|ok|error|timeout|rejected"}`,
    where `rejected` counts entries whose signature did not match;
  - `blitnoi_cache_storage_degraded`, which is 1 while the replica bypasses
    the store and 0 otherwise.

**FR-26. `AppTest`.** `blitnoi.testing.v1.AppTest` uses a process-local cache
unless the test sets `blitnoi.cache.backend` explicitly. So test suites do
not write to a production store by accident.

### 4.11 Object storage backend

**FR-27. Where entries go.**

- `blitnoi.cache.objectStoreUrl` names a bucket and a prefix:
  `s3://bucket/prefix`, `gs://bucket/prefix` or
  `azblob://container/prefix`.
- Query parameters: `endpoint` for a store compatible with S3
  (`s3://cache/app?endpoint=https://minio.internal:9000`), `region` for
  S3, `account` for the Azure storage account. Any other parameter is
  refused (FR-23).
- Credentials come from where each provider's own tools take them, never
  from a Blitnoï option:
  - S3: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and
    `AWS_SESSION_TOKEN`, profiles, and instance or pod roles;
  - Google Cloud Storage: `GOOGLE_APPLICATION_CREDENTIALS` and workload
    identity;
  - Azure: `AZURE_STORAGE_ACCOUNT_KEY`, `AZURE_STORAGE_SAS_TOKEN` or a
    managed identity.

  So the URL is not sensitive, and no secret sits in `config.toml`.
- Each entry is one object, under
  `<prefix>/blitnoi/<namespace>/<format version>/<generation>/<function key>/<value key>`.

**FR-28. Semantics on an object store.** FR-9 to FR-16 hold, with these
means:

- **`ttl`.** An entry's age is measured from the `last_modified` time the
  store gives, so that replicas need not agree on their clocks (H5). An
  expired entry is a miss, and the replica that meets it deletes it. The
  documentation recommends a lifecycle rule on the prefix, which deletes
  the objects nobody reads again (D-7).
- **`max_entries`.** A sweep, at most once a minute per function and per
  replica, lists the function's objects and deletes the oldest written
  beyond the limit. On an object store the limit is therefore
  least-recently-*written*, and it can be exceeded between two sweeps
  (§9, Q12).
- **`.clear()`.** The generations of H4 live in one small object per
  function and one per namespace. They are incremented with a conditional
  write (if-match on the object's version), retried on conflict, so that
  two replicas clearing at once both succeed and no clear is lost. The
  entries of older generations are left to the sweep and to the lifecycle
  rule.
- **Latency.** A hit costs one request to the store, typically 10 to
  100 ms, and the transfer of the entry. The documentation recommends the
  object store for values that take seconds to compute, and
  `blitnoi.cache.localTtl` for values read on every rerun (D-6).
- **Failures.** FR-17 applies. Logs name the store by scheme, bucket and
  endpoint, never with credentials or signed URLs.

---

## 5. Compatibility requirements

- **C-1. Off by default.**
  - With no `blitnoi.cache.*` option set (or `blitnoi.cache.backend =
    "memory"`) and no `cache_storage_manager`, caching behaves exactly as
    today: same entries, same metrics, same files under
    `~/.streamlit/cache`, same errors, and the same output from
    `blitnoi cache clear` as from `streamlit cache clear`.
  - As the extensions policy requires until an extension is used (P-2),
    the protobufs and `index.html` are byte-identical, and no new log line,
    warning or file appears.
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before the change.
  - The shared store is not an ambient extension (P-3): nothing changes
    until a `blitnoi.cache.*` option or the `st.App` parameter selects it.
  - The error paths of `"memory"` mode are not changed by this feature
    (P-1, P-2; §9, Q11). Disk read and unpickling errors still reach the
    app, as in Streamlit. Fail-soft (FR-8, FR-17) applies to the shared
    store only.
  - **Separate parity bug.** Today Blitnoï reports a disk write failure as
    `UnserializableReturnValueError` ("Cannot serialize the return
    value…"), while Streamlit lets the storage's
    `CacheStorageError("Unable to write to cache")` reach the app (§2.4).
    It is fixed on its own, toward Streamlit's behavior. It is not part of
    this feature, and it is not listed under "Things that differ".
- **C-2. Scripts unchanged.** No new parameter is added to `st.cache_data`
  or `st.cache_resource`. A valid Streamlit script cannot tell whether
  a shared store is in use, except through timing and through hits on
  values computed elsewhere.
- **C-3. Portability of configuration.** A `config.toml` with a
  `[blitnoi.cache]` table still works on Streamlit: Streamlit reports the
  table with its usual "is not a valid config option" warning, ignores it,
  and the app runs with a local cache (K-5). Streamlit ignores the
  `STREAMLIT_BLITNOI_CACHE_*` environment variables. Only
  `st.App(cache_storage_manager=...)` fails on Streamlit, with
  `TypeError`, and `blitnoi.ext.cache_storage` does not exist there (A-7).
- **C-4. Entries are not shared with Streamlit.** Blitnoï's entries (signed,
  and built on Blitnoï's own `CachedResult` and protobuf deltas) cannot be
  read by Streamlit, and the other way round. Running Streamlit and Blitnoï
  replicas on the same namespace gives no shared hits. It is not an error:
  such entries are misses.
- **C-5. Convergence with Streamlit.** If Streamlit ships a configurable
  cache storage (PR #14902, #16907), Blitnoï accepts Streamlit's parameter
  and option names with Streamlit's meaning (A-5). The `blitnoi.cache.*`
  options and the names of `blitnoi.ext.cache_storage` stay as aliases for
  at least one minor release, with a deprecation warning. Custom backends
  written for either keep working, because they share the interface
  (FR-24).
- **C-6. `persist="disk"` keeps working** with Streamlit's semantics
  (FR-9). It is not deprecated while Streamlit has it.
- **C-7. API surface.** The extensions policy (§7) summarizes this
  specification as "no API change". The specification keeps two
  additions, both within the policy's rules:
  - `cache_storage_manager` on `st.App` (FR-2), under A-1. It is the name
    Streamlit proposes (PR #14902), which makes convergence likely (A-4,
    A-5). It is the only way to configure a backend from Python rather
    than from `config.toml`.
  - the module `blitnoi.ext.cache_storage` (FR-24), under A-2. Custom
    backends import its exceptions, and `RedisCacheStorageManager` is what
    `cache_storage_manager` receives.

  No parameter is added to `st.cache_data` or `st.cache_resource` (C-2),
  and nothing is added to the top-level `st` namespace.
- **C-8. Frontend: Tier 0.** The feature lives entirely on the server. The
  deltas it replays are the ones the unchanged frontend already receives.
  It adds nothing to `index.html` (Tier 1), ships no component (Tier 2)
  and patches no bundle chunk (Tier 3).

---

## 6. Documentation requirements

- **D-1.** A "Sharing the cache between replicas" section in the README:
  - what is shared (FR-4) and what is not (FR-5);
  - the options of FR-1, with their environment variables, and the
    Kubernetes example;
  - the difference from `persist="disk"`;
  - that Streamlit ignores the `[blitnoi.cache]` table with a warning
    (K-5).

  The README's "Extensions" section lists the feature as Tier 0 with its
  status, and links to the extensions policy (policy D-1). For `st.App`
  code that must also run on Streamlit, it gives the portability pattern
  of A-7.
- **D-2.** A deployment guide for several replicas, which alexisdondon's
  comment asks for:
  - why sticky sessions are still required (sessions, WebSockets, media
    files, uploads);
  - sample settings for ingress-nginx (cookie affinity) and an AWS ALB
    (stickiness);
  - a minimal Kubernetes manifest with a Redis `Service`;
  - recommended Redis settings: `maxmemory` with an eviction policy such as
    `allkeys-lru`, persistence (RDB or AOF) if entries must survive a Redis
    restart, and an ACL user limited to the `blitnoi:<namespace>:*` keys.
- **D-3.** Keys and versions:
  - what changes a key and what does not (FR-8);
  - when to bump the namespace;
  - the effect of `blitnoi.cache.localTtl` on `.clear()`.
- **D-4.** Security:
  - why entries are signed;
  - how to generate and rotate the signing key;
  - that values are readable by anyone who can read the store;
  - the risk of `blitnoi.cache.allowUnsignedEntries`.
- **D-5.** Writing a custom backend: the interface of FR-24, thread safety,
  how to honor `ttl_seconds` and `max_entries`, `clear()` for stores that
  cannot list keys, and the Memcached example.
- **D-7.** Object storage:
  - the URL forms of FR-27, with a MinIO example;
  - where credentials come from for each provider, and the least
    privilege the prefix needs (list, read, write and delete on
    `<prefix>/blitnoi/<namespace>/*`);
  - a lifecycle rule for the prefix, and that requests are billed;
  - the store's own encryption at rest (SSE-S3, SSE-KMS, Google-managed or
    customer-managed keys), which answers part of §9, Q8.
- **D-6.** Performance guidance:
  - a hit transfers and unpickles the whole value, so very large DataFrames
    cost network time on every rerun;
  - `blitnoi.cache.localTtl` trades freshness for speed;
  - Redis limits a value to 512 MB, and Memcached's default item limit is
    1 MB.

---

## 7. Delivery (non-normative)

This section records the constraints that shape the implementation, and
the options for it. The technical design belongs in a separate document.

### 7.1 Hard constraints

- **H1. There is no storage layer to plug into yet.**
  - Blitnoï's `_DataCache` stores bytes directly in a `TTLCache` and in
    files, and `crates/blitnoi-cache` is empty.
  - The first step is internal: split `_DataCache` into the cache logic
    (keys, replay, background refresh, locks) and a `CacheStorage` that the
    memory/disk behavior implements, as Streamlit did in PR #6052.
  - Without that, neither Redis nor custom backends can be added cleanly.
- **H2. Pickling stays in Python, and on the interpreter lock.**
  - A shared store moves where the bytes live, not the cost of producing
    and reading them.
  - Every hit on a shared store also pays a network round trip and the
    transfer of the whole pickle. On a local network, figure about 1 ms plus
    the transfer (roughly 10 ms per 10 MB at 10 Gb/s), plus unpickling.
  - For small values this is cheap. For large DataFrames read on every
    rerun it can be slower than today's in-memory hit. `blitnoi.cache.localTtl`
    (FR-13) is the mitigation, and it costs freshness.
- **H3. A pickle from a shared store is code.** `pickle.loads` on bytes an
  attacker can write runs the attacker's code in every replica. Signing
  (FR-19) is the minimum. It must be checked before unpickling, and it must
  cover the key, so that an entry cannot be moved to another key.
- **H4. There is no cross-process atomicity for free.**
  - Today, generation counters in process memory stop a refresh that
    started before a `.clear()` from writing its result back.
  - With several replicas, those counters must live in the store. A
    practical design is one generation number per function and one for the
    namespace, stored in Redis and folded into the entry key. Then:
    - `clear()` becomes a single `INCR`, which is atomic and seen by every
      replica;
    - values computed under the old generation land under keys that nobody
      reads any more, and they expire or are deleted in the background;
    - the cost is one more lookup per read, which can be pipelined with the
      `GET`, or kept locally for up to `blitnoi.cache.localTtl`.
  - The same idea works for Memcached, which cannot list keys.
- **H5. Clocks.**
  - `stored_at` is `time.monotonic()`, which is meaningless in another
    process.
  - For Redis, the entry's age can be read from the store itself: the hard
    TTL minus the remaining `PTTL`. This needs no clock agreement.
  - For custom backends, the envelope carries a wall-clock write time, and
    FR-12 allows one second of difference between hosts.
- **H6. `max_entries` is not native to Redis.** Redis evicts per instance,
  not per group of keys. A per-function sorted set (key → last use), trimmed
  on write with a small script, gives FR-11's best-effort LRU. It adds one
  write per hit, which can be batched, or dropped in favor of
  least-recently-*written* (§9, Q4).
- **H7. Sessions, media and uploads stay per process** (§2.3). This feature
  does not make Blitnoï replicas stateless. The claim must not be made.
- **H8. Apache OpenDAL** (probed with 0.59.1 of 2026-09-08, §Appendix A).
  - It covers the object stores well: S3, Google Cloud Storage and Azure
    Blob Storage, with conditional writes, listing and `last_modified`.
  - Through it, Redis and Memcached offer only get, set, delete and stat:
    no per-key TTL (only one TTL for the whole store), no atomic counter,
    no conditional write. Redis therefore uses the `redis` crate directly,
    which OpenDAL already depends on.
  - It is still 0.x, and every minor release breaks its API: the version
    is pinned exactly, and each upgrade is a task of its own.
  - It builds with rustls on `ring` alone, as the rest of Blitnoï, with its
    `http-transport-reqwest-rustls-no-provider` feature. Blitnoï must then
    install `ring` as rustls's default provider before the first client is
    built, or the HTTP client panics.
  - It adds about 10 MB to the extension, stripped, and pulls `rsa` 0.9
    through the signers of Google Cloud Storage and Azure, which carries
    the advisory RUSTSEC-2023-0071. The advisory is to be checked with
    `cargo audit` and followed.
- **H9. Calls from Python.** OpenDAL and the `redis` crate are async.
  Script threads are not threads of the tokio runtime: a storage call
  releases the interpreter lock and waits on the runtime's handle. No
  storage call is ever made from a runtime thread, where waiting would
  panic.

### 7.2 Options for the client

| Option | For | Against |
|---|---|---|
| **A. Python `redis` client** (redis-py), an optional dependency (`pip install blitnoi[redis]`), with the backend written in Python against the new storage layer | Fastest to build. Mature: TLS, ACL, Sentinel and Cluster support. Releases the interpreter lock during socket I/O. Same language as the rest of `_caching.py`. | An extra Python dependency and its versions to track. Python code on the hot path, against design principle 3 ("Python runs only user code"). Connection pools must be checked on free-threaded Python. |
| **B. Rust client in `blitnoi-cache`** (`redis` crate on tokio, with rustls), exposed through PyO3 as a `CacheStorage` | No Python dependency. I/O runs outside the interpreter on the runtime Blitnoï already has. Fits principle 3 and the planned Rust cache store. One place to add signing and generations. | More work, and a larger binary. Cluster and Sentinel need extra crate features. The whole payload crosses the PyO3 boundary as `bytes`, once each way (cheap compared with pickling). |
| **C. Interface only**: ship FR-24 and let users write adapters, for example with redis-py | Least code in Blitnoï. Covers every store. | Everyone must write signing, namespacing, `max_entries` and outage handling themselves, or run without them. Does not meet the request ("bring your own *Redis*") out of the box. |

**Decision (2026-09-14): option B, extended.** The storage layer of the
built-in backends is Rust, in `crates/blitnoi-cache`:
- Redis through the `redis` crate: `INCR` for generations (H4), `SET` with
  `PX` for each entry's `ttl`, `PTTL` for ages (H5), and a script for
  `max_entries` (H6);
- the object stores through Apache OpenDAL (§4.11, H8).

Python keeps pickling, hashing, replay and the envelope's signature check,
before any unpickling (FR-19). Custom backends (FR-24) stay in Python.

**Multi-process deployments.**

- Several `blitnoi run` processes on one host, or `st.App` under an ASGI
  server with several workers, are replicas too. A Redis on `localhost` or a
  Unix socket serves them the same way.
- A shared-memory backend for a single host is possible later, through the
  same interface.
- Behind a load balancer, every replica must use the same namespace,
  signing key and Blitnoï entry format. During a rolling upgrade across a
  change of entry format, old and new replicas see each other's entries as
  misses (FR-8), which is safe.

### 7.3 Suggested delivery order

1. **Storage layer**, with no visible change. Split `_DataCache` (H1). The
   error paths of `"memory"` mode stay as they are (C-1). The mislabeled
   write error is fixed separately, as a parity bug. All parity tests stay
   green.
2. **Custom backends:** FR-2, FR-3, FR-24, and the options `blitnoi.cache.backend`,
   `blitnoi.cache.storageManager`, `blitnoi.cache.namespace` and `blitnoi.cache.signingKey`, with the
   envelope, signing, fail-soft (FR-17) and validation (FR-23). This already
   serves anyone who writes an adapter.
3. **Built-in Redis backend** (the `redis` crate, §7.2), with TLS, ACL,
   generations for `.clear()` (H4), ages measured by the store (H5), `ttl`
   and `max_entries` (H6).
4. **`blitnoi.cache.localTtl`, metrics (FR-25) and `blitnoi cache clear` (FR-16).**
5. **Object storage backend** (§4.11) through Apache OpenDAL, built with
   rustls on `ring` alone (H8). No request asks for a cache in a bucket
   (§2.1): this step waits for an operator who needs it, unless the object
   storage specification ([10827](speci_issue_10827.md)) brings OpenDAL
   into Blitnoï first.
6. **Documentation** (§6), with the Kubernetes guide.
7. **Later, optional:** a cross-replica compute lock (§9, Q5), Cluster and
   Sentinel, encryption (§9, Q8), Redis in front of an object store
   (§9, Q13).

---

## 8. Acceptance criteria

- **AC-1. Parity.** With no new option set, `tests/test_streamlit_parity.py`
  and `compat/run_e2e.py` give the same results as before, and
  `/_stcore/metrics` reports the same `cache_memory_bytes` values. New
  parity scenarios show that the unused extension changes nothing (P-2,
  policy D-3):
  - the protobufs sent and the `index.html` served are byte-identical;
  - no new log line, warning or file appears;
  - disk read, unpickling and write errors in `"memory"` mode behave as
    before this feature;
  - `blitnoi cache clear` prints what `streamlit cache clear` prints.
- **AC-2. Shared hit.**
  - Two `blitnoi run` processes (A and B, different ports) use the same Redis
    and namespace.
  - A function that increments a counter file and shows `st.write("x")` is
    called with the same argument on A, then on B.
  - The counter is incremented once. B returns an equal value and sends the
    same `st.write` element as A.
- **AC-3. Restart.** After A computes a value and both processes restart,
  the first call on either one is a hit.
- **AC-4. Namespaces.** With namespaces `n1` and `n2` and identical scripts,
  a value computed in `n1` is a miss in `n2`. `st.cache_data.clear()` in
  `n2` leaves `n1`'s keys and a key `other:foo` untouched.
- **AC-5. `ttl`.** With `ttl=2`, a value computed on A is a hit on B after
  1 s and a miss on both after 3 s.
- **AC-6. `max_entries`.** With `max_entries=2`, three different calls spread
  over A and B leave two entries of that function in the store once all
  writes have finished, and the least recently used one is gone.
- **AC-7. Clear.**
  - `f.clear()` on A makes the next call on B a miss (with
    `blitnoi.cache.localTtl=0`).
  - `f.clear(1)` removes only the entry for `1`.
  - A refresh or computation in flight on B during the clear does not bring
    the cleared value back.
- **AC-8. Outage.**
  - With Redis stopped, pages that call cached functions render with no
    error element, and each call computes its value.
  - Exactly one `WARNING` is logged per retry interval, not one per call.
  - After Redis restarts, the replica uses it again within
    `blitnoi.cache.retryInterval` seconds.
  - A `clear()` made during the outage is applied to the store on recovery.
- **AC-9. Timeout.** With Redis paused (`CLIENT PAUSE 10000`), a cached call
  returns within `blitnoi.cache.timeout` + the function's run time + 100 ms.
- **AC-10. Tampering.**
  - An entry replaced in Redis by a pickle whose `__reduce__` creates a file
    is never unpickled: the file does not appear. The call is a miss, and
    the signature warning is logged once.
  - The same holds for an unsigned entry.
  - With `blitnoi.cache.allowUnsignedEntries = true`, an unsigned entry written by
    Blitnoï itself is read.
- **AC-11. TLS and authentication.**
  - `rediss://` with the right CA connects.
  - A server certificate from another CA or for another host name puts the
    replica in degraded mode, with an `ERROR` naming the verification
    failure.
  - A wrong password does the same.
- **AC-12. Secrets.** Neither the password nor the signing key appears in
  logs, errors, metrics or `blitnoi cache clear` output, in any of the
  scenarios above. Passing `--blitnoi.cache.redisUrl` or
  `--blitnoi.cache.signingKey` as a flag, or either option through
  `App.run(config=...)`, is refused, as for other sensitive options (K-3).
- **AC-13. Out of scope stays local.** Redis `MONITOR` shows no command for
  calls to `st.cache_resource` functions, `scope="session"` functions, and
  functions matched by `blitnoi.cache.exclude`.
- **AC-14. Errors unchanged.**
  - A function returning a lambda still raises
    `UnserializableReturnValueError` with Streamlit's message.
  - With `persist="disk"` and `refresh_mode="background"`, Streamlit's
    incompatible-parameters error is raised.
  - With a shared store, a simulated write failure of the store raises
    nothing and returns the value.
- **AC-15. Validation.** Each row of FR-23 produces its message and
  `error_id`, and `blitnoi run` exits with status 1. With
  `blitnoi.cache.backend = "memory"`, a malformed `blitnoi.cache.redisUrl` is ignored.
- **AC-16. Custom backend.**
  - A dictionary-backed manager written against Streamlit's interface,
    whose `get` raises Streamlit's own `CacheStorageKeyNotFoundError`, works
    through `blitnoi.cache.storageManager`, then through
    `App(cache_storage_manager=...)`.
  - It receives keys with the namespace, and signed values.
- **AC-17. Background refresh.**
  - With `ttl=2, refresh_mode="background"` shared by A and B, a call on B
    3 s after A computed returns the stale value at once, and starts a
    refresh.
  - A later call on A gets the refreshed value.
  - A 5 s clock offset between A and B (simulated) does not change which
    reads are stale.
- **AC-18. Metrics.** With a shared store, the two families of FR-25 appear
  and count hits, misses and rejections, and
  `blitnoi_cache_storage_degraded` is 1 during an outage.
- **AC-19. `AppTest`.** An `AppTest` run in a project whose `config.toml`
  selects Redis sends no command to Redis unless the test sets
  `blitnoi.cache.backend` itself.
- **AC-20. Option spellings.**
  - `[blitnoi.cache] backend = "redis"` in `config.toml`,
    `STREAMLIT_BLITNOI_CACHE_BACKEND=redis` and
    `--blitnoi.cache.backend=redis` each select the Redis backend.
  - `st.get_option("blitnoi.cache.backend")` returns the value.
  - `st.set_option` on any `blitnoi.cache.*` option raises Streamlit's
    not-scriptable error (FR-3).
- **AC-21. API placement.**
  - `blitnoi.ext.cache_storage` exports the names of FR-24, and no new name
    appears in the top-level `st` namespace.
  - The signature parity check passes with `cache_storage_manager` in its
    allowlist for `App`, and fails for any other difference (A-6).

- **AC-22. Object store.** With `"objectstore"` on a MinIO bucket, AC-2,
  AC-3, AC-4 and AC-7 hold as they do with Redis.
- **AC-23. `ttl` on an object store.** With `ttl=2`, an entry written on A
  is a hit on B after 1 s, a miss on both after 3 s, and its object is gone
  once a replica has met it expired.
- **AC-24. Concurrent clears.** Two replicas clear the same function 50
  times at once while a third writes entries: no entry written before a
  clear is ever a hit after it, and no clear raises.
- **AC-25. Build.** In the extension's dependency tree, `cargo tree -i`
  finds neither `aws-lc-sys`, `openssl-sys` nor `native-tls`.
- **AC-26. Object store secrets.** No access key, token, SAS or signed URL
  appears in logs, errors, metrics or `blitnoi cache clear` output.

---

## 9. Open questions

- **Q1. Where the options live.**
  - Candidates:
    - a `[blitnoi]` section (`blitnoi.cacheStorage`), as first proposed;
    - a `[cache]` section (`cache.storage`);
    - environment variables only (`BLITNOI_CACHE_*`, like
      `BLITNOI_MAX_CONCURRENT_RUNS`).
  - `[cache]` reads better, but Streamlit may add a section of that name
    with another meaning (#16907 is heading that way). The README promises
    that extensions are "namespaced".
  - **Recommendation:** `[blitnoi]`, with the standard
    `STREAMLIT_BLITNOI_CACHE_*` environment variables. It fits the existing
    two-level option system (only `theme` allows deeper tables) and cannot
    collide with Streamlit.
  - Resolved by the extensions policy (§4, K-1 and K-3): a
    `[blitnoi.cache]` table, with options named `blitnoi.cache.<option>`
    (FR-1), environment variables such as
    `STREAMLIT_BLITNOI_CACHE_BACKEND`, and no flag for the sensitive ones.
- **Q2. Python or Rust client** (§7.2, A or B).
  - **Recommendation:** B, the Rust `redis` crate in `blitnoi-cache`, for the
    built-in backend. It adds no Python dependency, runs I/O on the tokio
    runtime Blitnoï already has, and gives the planned Rust cache store its
    first real content.
  - Deliver step 2 (the interface) first, so that redis-py users are served
    meanwhile.
  - Leave Cluster and Sentinel for later, unless a user needs them.
  - **Resolved (2026-09-14):** the `redis` crate for Redis, and Apache
    OpenDAL for the object stores (§7.2, H8, H9).
- **Q3. Required namespace or a default.**
  - A default derived from the script's path collides between apps that run
    the same path in containers.
  - A default derived from the script's content would empty the cache on
    every deploy, which defeats N2.
  - **Recommendation:** required, with the clear error of FR-23.
- **Q4. What `max_entries` evicts on a shared store.** True LRU costs a
  write per hit. Least-recently-*written* costs nothing on hits.
  - **Recommendation:** LRU, with batched updates of the last-use index at
    most once per second per key. It keeps Streamlit's meaning (the local
    `TTLCache` is LRU).
- **Q5. Cross-replica compute lock.** Should a miss take a short Redis lock
  (`SET NX PX`), so that one replica computes and the others wait for its
  value?
  - It prevents stampedes after a deploy or a `clear()`.
  - It adds a failure mode: a replica dies while it holds the lock.
  - **Recommendation:** not in the first delivery. Add it later as an
    opt-in option (`blitnoi.cache.computeLock`), with the lock lasting at most
    `blitnoi.cache.timeout` × 10 and waiters falling back to computing.
- **Q6. Startup and health when the store is down.**
  - **Recommendation:** start in degraded mode and keep `/_stcore/health`
    at 200, so that a Redis outage cannot take every replica out of the load
    balancer.
  - Offer `blitnoi.cache.required = true` for operators who prefer failing
    readiness.
- **Q7. Key rotation.** Are comma-separated signing keys (sign with the
  first, accept all) enough, or is a separate
  `blitnoi.cache.signingKeysPrevious` clearer?
  - **Recommendation:** comma-separated. It is one sensitive option, and a
    single environment variable to rotate.
- **Q8. Encryption at rest.** Should values be encrypted (for example with
  AES-GCM, from the same secret) so that readers of the store cannot see
  cached data?
  - **Recommendation:** not now. Rely on Redis ACLs and TLS, and state the
    limit (D-4). Reconsider if a user with regulated data asks for it.
- **Q9. Session state.** The opening post also asks for session state in
  Redis, and quantoid's 2023 comment (15 reactions) asks to restore it
  across visits.
  - **Recommendation:** a separate specification, limited to values that
    can be pickled (`runner.enforceSerializableSessionState`), keyed by an
    identity (`st.user`, or a trusted header), and restored when a session
    starts.
  - It must not be bundled with this one. It changes what end users see,
    and it touches the project's rule (3).
  - Live state shared by every session, with reruns when it changes, is
    specified apart, in [10067](speci_issue_10067.md), on the same Redis
    client.
- **Q10. Exceptions from Streamlit-written adapters.** Matching
  `CacheStorageKeyNotFoundError` by class name (FR-24) lets adapters that
  import Streamlit's exceptions work unchanged. It is also loose.
  - **Recommendation:** keep it. The alternative is a `streamlit` shim
    module, which Blitnoï otherwise avoids.
- **Q11. Fixing today's error paths in `"memory"` mode.**
  - Turning disk and unpickling errors into misses, and write errors into
    logged warnings, departs from Streamlit's behavior on failure paths.
  - **Recommendation:** do it, and list it under "Things that differ". A
    user never benefits from a "Cannot serialize the return value" message
    for a full disk.
  - Resolved by the extensions policy (§2, P-1 and P-2): not in this
    feature. With no `blitnoi.cache.*` option set, the error paths stay as
    they are, as in Streamlit. The mislabeled write error is a separate
    parity bug, fixed toward Streamlit's behavior (C-1).

- **Q12. `max_entries` on an object store.** Least-recently-*written*,
  enforced by a periodic sweep (FR-28), or an exact LRU through an index
  object per function, which costs a conditional write per hit?
  - **Recommendation:** the sweep. Object stores are for values that are
    few and costly, where the limit matters less than the `ttl`.
- **Q13. Redis in front of an object store.** Should `"redis"` with an
  `objectStoreUrl` keep entries in both, reading the object store on a
  Redis miss, so that entries survive a Redis flush without Redis
  persistence?
  - **Recommendation:** later, if an operator asks. Redis persistence (RDB
    or AOF) already covers restarts, and two stores double the ways to
    disagree.
- **Q14. The object stores in every wheel?** They add about 10 MB and the
  `rsa` advisory (H8). They could be a Cargo feature, built into the
  published wheels or into a separate variant.
  - **Recommendation:** in every wheel, for a drop-in install that works
    the same everywhere, unless the advisory stays unresolved at release.

---

## Appendix A. Evidence

- Issue #5849:
  - opening post: quantoid, 2022-12-13, 98 👍;
  - vdonato: 2022-12-15, and 2023-04-16 (6 reactions, PR #6052,
    `RuntimeConfig`, Python-file configuration);
  - sfc-gh-jcarroll: 2023-04-22 (sticky sessions guidance);
  - quantoid: 2023-06-06 (15 reactions, persistent session state);
  - alexisdondon: 2024-03-14 (17 reactions, Kubernetes guidelines);
  - isunli, ryanbales, TerraX3000, ThermodynamicBeta, RyPeck, syangdh and
    14 others: "+1"s and follow-ups from 2024 to 2026.
- Issue #1546: puhoshville, 2020-06-06. Memcached for replicas behind a load
  balancer, with a fork sketch.
- Issue #5965: rharneja, 2023-01-16. Kubernetes pods, "scaled in a true
  stateless manner".
- Issue #16907: lukasmasuch, 2026-09-09. Deprecate `persist` for
  configurable storage; cites #4859 and #3018.
- PR #14902: lukasmasuch, 2026-04-23, open.
  `st.App(cache_storage_manager=...)` and its feasibility table.
- Issue #3018 (22 👍), PR #16293 (open, 2026-08-02), issue #14558 and
  forum thread 33728 (3,378 views), as of 2026-09-14.
- PR #6052: kajarenc, merged 2023-03-02. `CacheStorage`,
  `CacheStorageManager`, `InMemoryCacheStorageWrapper`.
- Streamlit, `.venv/lib/python3.13/site-packages/streamlit/`:
  - `runtime/caching/storage/cache_storage_protocol.py`,
    `local_disk_cache_storage.py`, `in_memory_cache_storage_wrapper.py`;
  - `runtime/caching/cache_data_api.py`: `get_storage_manager`,
    `read_result`, `write_result`, `clear_all`;
  - `web/cache_storage_manager_config.py`, `web/server/server.py`,
    `web/server/starlette/starlette_app.py` (`App.__init__`),
    `web/cli.py` (`cache clear`);
  - `config.py`: the warning for unknown options, and `runner.cacheHashSeed`.
- Blitnoï:
  - `python/blitnoi/_caching.py`: `_DataCache`, `_ResourceCache`,
    `TTLCache`, `_replay`, `_function_key`, `_value_key`,
    `CachedFunc._miss`, `CacheDataAPI.clear`, `memory_stats`;
  - `crates/blitnoi-cache/src/lib.rs`, a placeholder;
  - `crates/blitnoi-py/src/runner.rs`: `Delta.__reduce__`,
    `delta_from_bytes`;
  - `python/blitnoi/_delta_generator.py`: `_id = str(id(self))`;
  - `python/blitnoi/_config.py`: sensitive options and `env:` values;
  - `python/blitnoi/_config_options.py`;
  - `python/blitnoi/_app.py`: `App.__init__`;
  - `python/blitnoi/cli.py`, which has only `run`;
  - `python/blitnoi/_runner.py`: `cache_stats`;
  - README: "Design principles", "Architecture / Planned", "Things that
    differ", "Non-goals".

- Apache OpenDAL, probed on 2026-09-14 with 0.59.1 (2026-09-08), in a
  scratch project outside the repository:
  - capabilities, in `opendal-service-s3-0.59.1/src/backend.rs:1047-1144`,
    `opendal-service-gcs-0.59.1/src/backend.rs:344-419`,
    `opendal-service-azblob-0.59.1/src/backend.rs:392` and
    `opendal-service-redis-0.59.1/src/backend.rs:294`;
  - Redis through OpenDAL only issues GET, GETRANGE, EXISTS, SET, SETEX and
    DEL, with one `default_ttl` (`opendal-service-redis-0.59.1/src/core.rs:205`);
  - with `default-features = false` and
    `http-transport-reqwest-rustls-no-provider`, `cargo tree -i` finds no
    `aws-lc-sys`, `openssl-sys`, `native-tls` or `cmake`; the default
    `http-transport-reqwest-rustls` pulls `aws-lc-sys` 0.45;
  - reqwest 0.13 panics when no rustls provider is installed
    (`reqwest-0.13.5/src/async_impl/client.rs:2499-2507`);
  - a minimal release binary grows from 1.26 MB to 11.42 MB stripped with
    seven services;
  - upgrade notes for each breaking release in
    `opendal-core-0.59.1/src/docs/upgrade.md`.

## Appendix B. Glossary

- **Replica:** one of several processes serving the same app, usually
  behind a load balancer.
- **Sticky sessions (session affinity):** the load balancer sends every
  request of a browser to the same replica.
- **Shared store:** a cache backend outside the process that all replicas
  reach, such as Redis.
- **Namespace:** the part of every key that separates one app's entries
  from another's in the same store.
- **Entry:** one cached call: the pickled `CachedResult` (the value and the
  elements to replay) plus Blitnoï's envelope (format version, write time,
  signature).
- **Degraded mode:** the state in which a replica bypasses an unavailable
  store and uses a local cache.
- **Hard TTL:** how long an entry is kept. It equals `ttl`, or `ttl` × the
  background refresh multiplier for background caches.
- **Generation:** a counter stored with a function's or a namespace's keys,
  incremented by `clear()`, so that every replica stops seeing older entries
  at once.
