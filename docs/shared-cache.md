# Shared cache

A guide to sharing `st.cache_data` between the replicas of an app: several
`blitnoi run` processes, pods behind a load balancer, or the workers of
`st.App` under an ASGI server. A value is computed once for all of them,
and survives their restarts. The options are listed in
[Extensions](extensions/shared-cache.md), and the design is in the
[specification](specs/speci_issue_5849.md).

## What is shared

- **Shared:** the global `st.cache_data` caches, the query caches of
  `st.connection` included.
- **Not shared:** `st.cache_resource`, whose contract is to hand the same
  live object to every caller (connections, models, locks); `scope="session"`
  caches, which die with their session; and the functions
  `blitnoi.cache.exclude` names, by `module.qualname` with `*` for any
  characters.
- **Session isolation.** A session cache lives in memory. Combining
  `scope="session"` with disk persistence raises an error. See
  [Session scope and persistence](extensions/shared-cache.md#session-scope-and-persistence).
- **Not `persist="disk"`.** `persist="disk"` keeps entries in files on one
  host. With a shared store, such a function's entries go to the store, not
  to files, and never expire, as `persist` ignores the `ttl`.
- **On Streamlit.** Streamlit warns that the `[blitnoi.cache]` options are
  not valid, ignores them, and runs with its local cache.

## Choosing a store

| Store | Option | For |
|---|---|---|
| Redis | `backend = "redis"` | Most deployments: a hit costs about a millisecond on a local network |
| A bucket | `backend = "objectstore"` | Values that take seconds to compute, kept cheaply and long; see [the bucket guide](object-storage.md#a-shared-cache-in-a-bucket) |
| Your own | `backend = "custom"` | Memcached, a database, or anything else: see [Writing a backend](#writing-a-backend) |

```toml
# .streamlit/config.toml
[blitnoi.cache]
backend = "redis"
redisUrl = "env:REDIS_URL"                  # rediss://app:****@cache.internal:6380/0
namespace = "sales-dashboard"
signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"
```

The `env:NAME` form reads an environment variable, so that no secret sits
in the file. `redisUrl` and `signingKey` are sensitive: they come from
config files and the environment (`STREAMLIT_BLITNOI_CACHE_REDIS_URL`,
`STREAMLIT_BLITNOI_CACHE_SIGNING_KEY`), never from a command-line flag.

With `st.App`, a manager can be given in code instead:

```python
import os
import streamlit as st

options = {}
if hasattr(st, "ext"):  # Blitnoï: the same file runs on Streamlit
    from blitnoi.ext.cache_storage import RedisCacheStorageManager

    options["cache_storage_manager"] = RedisCacheStorageManager(
        os.environ["REDIS_URL"],
        namespace="sales-dashboard",
        signing_key=os.environ["BLITNOI_CACHE_SIGNING_KEY"],
    )
app = st.App("app.py", **options)
```

## Several replicas

The cache is shared; sessions are not. A session lives in the process that
opened its WebSocket, with its state, its media files and its uploads, so a
load balancer must send each browser back to the same replica: sticky
sessions stay required. With `blitnoi.sessions.backend = "store"`, the
session's state resumes on any replica ([Durable sessions](sessions.md#deploying)),
and affinity is only needed for the media files and uploads, as a
performance rather than a correctness requirement.

With ingress-nginx, cookie affinity, and timeouts long enough for
WebSockets and large uploads:

```yaml
metadata:
  annotations:
    nginx.ingress.kubernetes.io/affinity: "cookie"
    nginx.ingress.kubernetes.io/session-cookie-name: "blitnoi-affinity"
    nginx.ingress.kubernetes.io/session-cookie-max-age: "86400"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
    nginx.ingress.kubernetes.io/proxy-send-timeout: "3600"
```

With an AWS Application Load Balancer, through the AWS Load Balancer
Controller:

```yaml
metadata:
  annotations:
    alb.ingress.kubernetes.io/target-group-attributes: >-
      stickiness.enabled=true,stickiness.type=lb_cookie,stickiness.lb_cookie.duration_seconds=86400
```

A minimal deployment: the app's replicas, and a Redis `Service` they share.

```yaml
apiVersion: v1
kind: Secret
metadata: {name: sales-dashboard}
stringData:
  REDIS_URL: redis://sales:change-me@redis:6379/0
  BLITNOI_CACHE_SIGNING_KEY: paste-a-random-string-of-at-least-32-characters
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: sales-dashboard}
spec:
  replicas: 3
  selector: {matchLabels: {app: sales-dashboard}}
  template:
    metadata: {labels: {app: sales-dashboard}}
    spec:
      containers:
        - name: app
          image: registry.example.com/sales-dashboard:42
          args: ["blitnoi", "run", "app.py", "--server.headless", "true"]
          ports: [{containerPort: 8501}]
          envFrom: [{secretRef: {name: sales-dashboard}}]
          readinessProbe: {httpGet: {path: /_stcore/health, port: 8501}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: redis}
spec:
  replicas: 1
  selector: {matchLabels: {app: redis}}
  template:
    metadata: {labels: {app: redis}}
    spec:
      containers:
        - name: redis
          image: redis:7-alpine
          args: ["redis-server", "/etc/redis/redis.conf"]
          ports: [{containerPort: 6379}]
          volumeMounts: [{name: config, mountPath: /etc/redis}]
      volumes: [{name: config, configMap: {name: redis}}]
---
apiVersion: v1
kind: Service
metadata: {name: redis}
spec:
  selector: {app: redis}
  ports: [{port: 6379}]
```

The app's `config.toml` is the one above, with `redisUrl = "env:REDIS_URL"`.
If Redis is down when a replica starts, the replica starts all the same,
with a local cache and an error in its log, and `/_stcore/health` stays
healthy, so that an outage of the cache never takes the replicas out of the
load balancer.

Redis settings for a cache:

```conf
# redis.conf, from the ConfigMap "redis"
maxmemory 2gb
maxmemory-policy allkeys-lru
# Keep entries across a restart of Redis (optional).
appendonly yes
# One user per app, limited to its namespace's keys.
user default off
user sales on >change-me resetkeys ~blitnoi:sales-dashboard:* resetchannels -@all +ping +client|setinfo +eval +evalsha +script|load +get +set +pttl +pexpire +incr +unlink +zadd +zcard +zrange +zrem +sadd +smembers +time
```

- `maxmemory` with `allkeys-lru` lets Redis evict what it cannot keep: an
  evicted entry is a miss, never an error.
- Without persistence, a restart of Redis empties the cache: the replicas
  compute again.
- The user's commands are those of Blitnoï's scripts, and its keys those of
  one namespace; `client|setinfo` lets the client name itself as it
  connects, which it does not need, but which `ACL LOG` would otherwise
  list as refused. These rules were checked against Redis 7.
- Over another network than the pods', use `rediss://`: a password sent
  without TLS to another host is warned about at startup.

## Keys and versions

- **The key of an entry** is the app's namespace, Blitnoï's entry format,
  the function's key, from its module, name and source, and the value's
  key, from its arguments. Apps with other namespaces never see each
  other's entries.
- **Changing a cached function's source** changes its key: the new code
  never reads the old code's entries.
- **Changes outside the function do not**: a helper it calls, a data file,
  a library upgrade. When such a change must empty the cache, put a version
  in the namespace (`sales-dashboard-v42`), or run `blitnoi cache clear
  app.py`, which clears every entry of the namespace and says how many.
- **An entry that cannot be read**, written by another version of Blitnoï or
  for a module that is gone, is a miss, and the next write replaces it. A
  rolling upgrade is safe.
- **Clears reach every replica**: `f.clear()`, `f.clear(*args)` and
  `st.cache_data.clear()`, once they return, leave no replica a hit on what
  they cleared, and a value computed or refreshed before the clear is never
  read after it. There are two exceptions. With `blitnoi.cache.localTtl`, a
  replica that keeps a copy can serve it for that many seconds. And a clear
  made while the store is unreachable is applied once it is back: other
  replicas may serve the entries until then.

## Security

- **Why entries are signed.** An entry is a pickle, and unpickling runs
  code: whoever can write to the store could otherwise run code in every
  replica. Each entry is signed with HMAC-SHA256, over its format, its key,
  its write time and its bytes, and Blitnoï checks the signature before
  anything is unpickled. An entry whose signature does not match is a miss,
  logged once per function, and counted as `rejected` in the metrics.
- **The signing key** has at least 32 characters, and every replica of a
  namespace uses the same one:

  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(48))"
  ```

- **Rotating it:** set `signingKey = "new,old"` on every replica, which then
  signs with the first and accepts both; once the entries signed with the
  old key have been rewritten or have expired, set `signingKey = "new"`.
- **Values are readable.** Signing prevents tampering, not reading: whoever
  can read the store can read the cached values. Protect the store with
  Redis ACLs and TLS, or with the bucket's permissions and encryption.
- **`allowUnsignedEntries = true`** turns signing off. Use it only with a
  store that no one but the replicas can write to: anyone who can write an
  entry can run code in every replica.
- **Secrets never show:** passwords, signing keys, access keys and signed
  URLs appear in no log, error, metric or `blitnoi cache clear` output.

## Writing a backend

A backend implements Streamlit's cache storage interface, which
`bn.ext.cache_storage` exports, and which objects meet by their methods, not
their class: an adapter written for Streamlit works as it is.

- `CacheStorageManager.create(context)` makes one storage per cached
  function. `context` has the `function_key`, which holds the namespace
  and the entry format, the `function_display_name`, `ttl_seconds`,
  `max_entries`, `persist` and `max_size_bytes`. `check_context(context)`
  may refuse a function when it is decorated, and `clear_all()`, optional,
  clears every entry of the namespace.
- `CacheStorage` has `get(key)`, which raises `CacheStorageKeyNotFoundError`
  for a miss, `set(key, value)`, `delete(key)`, `clear()` and, optional,
  `close()`. Values are opaque bytes, which Blitnoï has signed.
- **Several threads** call a storage at once, and free-threaded Python runs
  them in parallel: share a client that is safe for that, or a pool.
- **`ttl_seconds` and `max_entries`** are the backend's to keep, as well as
  it can. Blitnoï never returns an entry older than its `ttl`, as entries
  carry their write time.
- **`max_size_bytes`**, `st.cache_data(max_size=...)` in bytes, and
  `server.maxCacheDataSize` limit the pickled bytes Blitnoï keeps in
  memory. As in Streamlit, a custom storage honors `max_size` only if
  it evicts by size itself, and the process-wide budget counts only the
  local memory: the Redis and bucket backends ignore both, and their store
  keeps to its own limit (`maxmemory` above).
- **Failures** are Blitnoï's to handle: any exception, but a key not found,
  counts as a failure, and three in a row make the replica use a local
  cache for `retryInterval` seconds.
- **A store that cannot list its keys** clears a function by changing its
  prefix, with a generation counter kept in the store itself.

A Memcached backend, with pymemcache:

```python
# my_cache.py
from blitnoi.ext.cache_storage import CacheStorageKeyNotFoundError


class MemcachedStorage:
    def __init__(self, client, context):
        self._client, self._context = client, context
        self._function = context.function_key

    def _prefix(self):
        # A clear increments the generation: the older keys are never read.
        generation = self._client.get(f"{self._function}:generation") or b"0"
        return f"{self._function}:{int(generation)}"

    def get(self, key):
        value = self._client.get(f"{self._prefix()}:{key}")
        if value is None:
            raise CacheStorageKeyNotFoundError(key)
        return value

    def set(self, key, value):
        ttl = self._context.ttl_seconds
        expire = 0 if ttl is None or ttl == float("inf") else int(ttl)
        self._client.set(f"{self._prefix()}:{key}", value, expire=expire)

    def delete(self, key):
        self._client.delete(f"{self._prefix()}:{key}")

    def clear(self):
        if self._client.incr(f"{self._function}:generation", 1) is None:
            self._client.set(f"{self._function}:generation", b"1")


class MemcachedManager:
    def __init__(self, client):
        self._client = client

    def create(self, context):
        return MemcachedStorage(self._client, context)

    def check_context(self, context):
        pass


def factory():
    from pymemcache.client.base import PooledClient

    return MemcachedManager(PooledClient("memcached:11211"))
```

```toml
[blitnoi.cache]
backend = "custom"
storageManager = "my_cache:factory"
namespace = "sales-dashboard"
signingKey = "env:BLITNOI_CACHE_SIGNING_KEY"
```

## Performance

- **A hit transfers and unpickles the whole value.** A 10 MB DataFrame
  costs about 10 ms on a 10 Gb/s network, and its unpickling, on every
  rerun that reads it. A local cache, in memory, costs the unpickling only.
- **`blitnoi.cache.localTtl`** keeps, on each replica, a copy of the entries
  it reads or writes for that many seconds, whose hits do not reach the
  store: it suits large values read on every rerun, and costs freshness,
  as a clear elsewhere can be missed for that long.
- **Limits of the stores:** Redis keeps a value of at most 512 MB, and
  Memcached's items are at most 1 MB unless it is started with a larger
  `-I`. A value over the limit fails to be written, and is computed again
  the next time.
- **A bucket** costs a few requests of 10 to 100 ms per hit, which suits
  values that take seconds to compute.
- **Watch it:** `/_stcore/metrics` counts the store's requests by operation
  and result (`blitnoi_cache_storage_requests_total`), and shows
  `blitnoi_cache_storage_degraded` at 1 while a replica bypasses the store.
  With the [run metrics](observability.md#run-metrics),
  `blitnoi_cache_shared_hits_total` counts, by function, the lookups the
  store answered, among Streamlit's `cache_lookups_total{result="hit"}`.
