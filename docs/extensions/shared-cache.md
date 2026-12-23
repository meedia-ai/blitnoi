# Shared cache

The replicas of an app, and the workers of `st.App` under an ASGI server,
can share the entries of `st.cache_data` through a store, so that a value
is computed once for all of them and survives their restarts. Scripts do
not change. The [shared cache guide](../shared-cache.md) covers deployments on
Kubernetes, keys and versions, security, custom backends and performance;
the design is in the [specification](../specs/speci_issue_5849.md).

```toml
# .streamlit/config.toml
[blitnoi.cache]
backend = "redis"
redisUrl = "env:REDIS_URL"            # rediss://app:****@cache.internal:6380/0
namespace = "sales-dashboard"
signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"
```

- **Stores:** Redis, built in, over `redis://`, `rediss://` (TLS, whose
  certificate is always checked) and `unix://`; a bucket
  (`backend = "objectstore"`, `s3://bucket/prefix`, with the provider's
  credentials; see the [bucket guide](../object-storage.md#a-shared-cache-in-a-bucket));
  or any store, through Streamlit's cache storage interface, which
  `bn.ext.cache_storage` exports (`backend = "custom"`). `st.App(...,
  cache_storage_manager=...)` takes a manager, over the options.
- **What is shared:** the global `st.cache_data` caches. `st.cache_resource`,
  `scope="session"` caches and the functions `exclude` names stay in memory.
- **Same results as the local cache:** `ttl`, `max_entries`, replays of
  elements and background refreshes behave as Streamlit's, across
  replicas; `f.clear()` and `st.cache_data.clear()` reach every replica.
- **Signed entries:** each entry is signed, and checked before anything is
  unpickled, as a pickle is code. Values stay readable by whoever can read
  the store.
- **Failures never reach the page:** a failing store is bypassed for
  `retryInterval` seconds, with a local cache and one warning.
- **Tools:** `blitnoi cache clear [app.py]` clears the namespace too, and
  `/_stcore/metrics` counts the store's requests. `AppTest` keeps a local
  cache unless the test sets `blitnoi.cache.backend` itself, and a wrong
  configuration stops `blitnoi run` with status 1.
- **Where the persistent cache lives:** `st.cache_data(persist="disk")`
  writes under `~/.streamlit/cache`, and `blitnoi.cache.persistDir` names
  another folder ([specification](../specs/speci_issue_3018.md)): a disk meant
  for the cache, a container whose home is read-only, or two apps of one
  user that must not share entries. `~` is expanded and a relative path is
  taken from the working directory when the server starts; `blitnoi cache
  clear` reports the configured folder. Both the command and
  `st.cache_data.clear()` remove regular files whose names match the cache
  format, including temporary writes. They preserve the folder, skip links
  and leave subdirectories alone. Use a dedicated directory. A file with
  the exact name of a cache entry is indistinguishable from that entry.
  A folder that is itself a symbolic link, such as a mounted volume, is
  cleared where it points. When the folder cannot be cleared, the command
  still clears the shared namespace and exits with status 1.

| Option | Default | Meaning |
|---|---|---|
| `blitnoi.cache.backend` | `"memory"` | `"memory"`, Streamlit's local cache, `"redis"`, `"objectstore"` or `"custom"` |
| `blitnoi.cache.storageManager` | `""` | For `"custom"`: `"package.module:factory"` |
| `blitnoi.cache.redisUrl` | `""` | For `"redis"`; sensitive: from config files and the environment only |
| `blitnoi.cache.redisCaFile` | `""` | The authorities `rediss://` trusts; the system's when empty |
| `blitnoi.cache.objectStoreUrl` | `""` | For `"objectstore"`: `s3://bucket/prefix`, with `endpoint` and `region` |
| `blitnoi.cache.timeout` | `2.0` | Seconds each operation on Redis or a bucket may take |
| `blitnoi.cache.namespace` | `""` | The app's namespace in the store; required when shared |
| `blitnoi.cache.signingKey` | `""` | Sensitive: from config files and the environment only |
| `blitnoi.cache.allowUnsignedEntries` | `false` | Whether entries go unsigned |
| `blitnoi.cache.retryInterval` | `30.0` | Seconds a failing store is bypassed |
| `blitnoi.cache.localTtl` | `0.0` | Seconds a replica keeps a copy of each entry; 0 for none |
| `blitnoi.cache.exclude` | `[]` | Cached functions kept in memory, by `module.qualname` |
| `blitnoi.cache.persistDir` | `""` | The folder of `persist="disk"`; `~/.streamlit/cache` when empty |

## Session scope and persistence

Blitnoï refuses `scope="session"` with `persist=True` or `persist="disk"`, and
raises `StreamlitIncompatibleParametersError`: files are shared across
sessions, and one could read another's. Streamlit accepts it. Remove `persist`
from the decorator: the session's data stays in memory, and expires with it.

For a local persistent cache, `f.clear(arg)` removes every language variant
of that call even after a restart or a change of catalogs. Shared stores
support deletion by exact key. The clearing worker uses the app's available
locales, its current locale and those it has seen for the function. To retire
a locale used only by other replicas, use `f.clear()` to clear the function.
