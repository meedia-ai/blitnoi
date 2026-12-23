# Deploying an app

Blitnoï is a server: `blitnoi run app.py` serves the app on a port, and
whatever serves web applications serves it. This guide covers what a
deployment needs to get right: a container image, a reverse proxy that
passes the WebSocket, a service that restarts it, several replicas, and
Windows. Its companions are [Security](security.md), for the protections
and a deployment checklist, and [Observability](observability.md), for the
metrics an operator watches.

## What every deployment needs

- **One long-lived WebSocket per tab**, `/_blitnoi/session`, below
  `server.baseUrlPath`. Every proxy in front must pass the `Upgrade` and
  keep the connection open: the server pings every 30 seconds
  (`server.websocketPingInterval`), so an idle timeout of a minute or more
  is enough.
- **The browser's `Host` and `Origin` must agree**, or the WebSocket is
  refused with 403, which leaves the page on "Connecting". A proxy that
  rewrites `Host` to the server's address must give it back, or the public
  origin must be listed in `server.corsAllowedOrigins`.
- **A session lives in the process that opened it.** Several replicas need
  sticky sessions, or [durable sessions](sessions.md#deploying) and
  affinity for uploads and media files only.
- **A health check**: `GET /_stcore/health` answers `ok` once the server
  listens.
- **An orderly stop**: on `SIGTERM`, the server stops taking sessions, ends
  those it has (running their `on_end` functions, writing them to the store
  when there is one), and exits. Give it the seconds that takes.

The options that matter, as flags, environment variables
(`STREAMLIT_SERVER_PORT`, `STREAMLIT_BLITNOI_...`) or `.streamlit/config.toml`:

| Option | In production |
|---|---|
| `server.headless` | `true`: no browser to open |
| `server.address`, `server.port` | `0.0.0.0` in a container, `127.0.0.1` behind a proxy on the same machine |
| `server.baseUrlPath` | The path the proxy serves the app under, such as `sales` |
| `server.allowedHosts` | The app's host names |
| `blitnoi.overload.maxSessions` | What the machine holds, so that it turns new viewers away instead of slowing everyone |
| `client.showErrorDetails` | `"none"` |

## A container image

`pip install blitnoi` is enough in an image of your own. The repository also
has a base image, with Blitnoï built from its sources; build it once, from a
checkout:

```bash
git clone <blitnoi repository> && cd blitnoi
docker build -f scripts/docker/Dockerfile -t blitnoi .
```

[`scripts/docker/Dockerfile`](../scripts/docker/Dockerfile) builds the
frontend from Streamlit's pinned source archive, checked against its digest,
in a `node:24.21.0` stage, compiles the Rust extension, and installs the
wheel in `python:3.13-slim`. The build needs the network, for the archive and
the frontend's packages. The
image runs as a user of its own, listens on `0.0.0.0:8501`, headless, and
declares the health check.

An app's image starts from it:

```dockerfile
FROM blitnoi
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["blitnoi", "run", "app.py"]
```

```bash
docker build -t sales-dashboard .
docker run -p 8501:8501 sales-dashboard
```

- **Secrets** go in at runtime: mount `.streamlit/secrets.toml`
  (`-v ./secrets.toml:/app/.streamlit/secrets.toml:ro`), or pass environment
  variables; never `COPY` them into the image.
- **Free-threaded Python** runs as many scripts at once as there are cores:
  build the base image on a free-threaded Python (3.15t) instead, without the
  `fast` extra the Dockerfile installs, for an app whose sessions run long
  scripts at the same time ([free-threaded
  Python](getting-started.md#on-free-threaded-python)).
- **`docker stop`** sends `SIGTERM` and waits 10 seconds: give more
  (`--stop-timeout`) to an app whose sessions go to a store.

## Behind a reverse proxy

### nginx

```nginx
location /sales/ {
    proxy_pass http://127.0.0.1:8501;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $http_host;   # with its port, as Origin has it
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 3600s;
    client_max_body_size 200m;    # server.maxUploadSize
}
```

with `blitnoi run app.py --server.baseUrlPath sales --server.address
127.0.0.1`. Served at the root, the location is `/` and the app needs no
`baseUrlPath`.

`$http_host` and not `$host`: `$host` drops the port, which the browser's
`Origin` keeps, and on a port other than 80 or 443 the WebSocket is refused.
Without the header, nginx sends the upstream's own address, and the page
stays on "Connecting". Both were checked with this configuration, in a
container, behind nginx.

### Caddy

```caddy
apps.example.org {
    handle /sales* {
        reverse_proxy 127.0.0.1:8501
    }
}
```

Caddy passes WebSockets and the `Host` as they are, and gets the
certificate.

### Traefik

```yaml
http:
  routers:
    sales:
      rule: "Host(`apps.example.org`) && PathPrefix(`/sales`)"
      service: sales
  services:
    sales:
      loadBalancer:
        sticky:
          cookie: {name: blitnoi-affinity}
        servers:
          - url: "http://sales:8501"
```

Traefik passes WebSockets as they are; the sticky cookie keeps each browser
on its replica.

### IIS

IIS forwards to Blitnoï with **URL Rewrite** and **Application Request
Routing** (ARR):

1. Install the **WebSocket Protocol** feature of IIS (Server Manager, Web
   Server, Application Development), URL Rewrite and ARR. Without the
   WebSocket feature, the handshake fails and the browser gets 502.
2. In ARR's server proxy settings, check **Enable proxy**, and set the
   **response timeout** above a minute.
3. Keep the browser's `Host`, which the WebSocket's origin check compares
   with its `Origin`:

   ```bat
   %windir%\system32\inetsrv\appcmd.exe set config -section:system.webServer/proxy -preserveHostHeader:true /commit:apphost
   ```

4. The site's `web.config`:

   ```xml
   <configuration>
     <system.webServer>
       <rewrite>
         <rules>
           <rule name="blitnoi" stopProcessing="true">
             <match url="(.*)" />
             <action type="Rewrite" url="http://127.0.0.1:8501/{R:1}" />
           </rule>
         </rules>
       </rewrite>
       <security>
         <requestFiltering>
           <requestLimits maxAllowedContentLength="209715200" />
         </requestFiltering>
       </security>
     </system.webServer>
   </configuration>
   ```

Windows authentication in IIS can tell Blitnoï who the viewer is: forward
the user in a header, and name it in `server.trustedUserHeaders`
([Accounts and sign-in](authentication.md)).

## As a service

### systemd

```ini
# /etc/systemd/system/sales-dashboard.service
[Unit]
Description=Sales dashboard
After=network-online.target

[Service]
User=blitnoi
WorkingDirectory=/srv/sales-dashboard
ExecStart=/srv/sales-dashboard/.venv/bin/blitnoi run app.py --server.address 127.0.0.1 --server.headless true
Restart=on-failure
TimeoutStopSec=60
EnvironmentFile=-/etc/sales-dashboard.env

[Install]
WantedBy=multi-user.target
```

`systemctl stop` sends `SIGTERM`; `TimeoutStopSec` is how long the orderly
stop may take. Secrets in `EnvironmentFile` stay out of the unit, and out of
`ps`.

### Windows

Windows has no service wrapper for a console program: run Blitnoï under a
service manager such as [WinSW](https://github.com/winsw/winsw) or
[NSSM](https://nssm.cc), which start it at boot, restart it, and stop it with
`Ctrl-C`, which Blitnoï handles as `SIGTERM`. The command is the same,
`blitnoi run app.py --server.address 127.0.0.1 --server.headless true`,
behind IIS as above. A single user's app needs no server at all:
[`blitnoi bundle`](bundle.md) makes it a program to double-click.

## Several replicas

- **Sticky sessions** keep each browser on the replica that has its
  session; with [durable sessions](sessions.md#deploying), a session that
  lands elsewhere resumes there, and affinity matters only for uploads and
  media files.
- **The cache** of `st.cache_data`, and `bn.ext.server_state`, can be
  shared through Redis or a bucket ([Shared cache](shared-cache.md),
  [Shared state](shared-state.md)).
- **Kubernetes**: a `Deployment` with the health check as its readiness and
  liveness probes, `terminationGracePeriodSeconds` long enough for the
  orderly stop, and an ingress with cookie affinity and long timeouts; the
  [shared cache's guide](shared-cache.md#several-replicas) has the
  manifests, for ingress-nginx and for an AWS load balancer.
- **Overload**: with `blitnoi.overload.maxSessions`, a replica that is full
  answers new viewers with 503 and `Retry-After`; the frontend
  tries again, and a load balancer that retries on 503 sends the viewer to
  another replica ([overload](specs/overload.md)).

## Many apps behind one gateway

An organization that hosts many apps puts one program in front of them,
which signs viewers in and starts, sleeps and replaces the processes. Each
app then trusts the gateway's signature, and a supervisor drives it through
a control endpoint and a ready file: [Behind a gateway](gateway.md).
