"""Blitnoï's own configuration options, under `blitnoi.<section>.<option>`.

Streamlit's options are generated in `_config_options`. Blitnoï's follow the
extensions policy (docs/specs/extensions_policy.md, section 4):

- a name is `blitnoi.`, a section in one lowercase word, which may hold
  digits (`i18n`), and a camelCase option, written in config.toml as a `[blitnoi.<section>]` table;
- the environment variable and the flag follow from the name as for
  Streamlit's options: `blitnoi.cache.backend` is set by
  `STREAMLIT_BLITNOI_CACHE_BACKEND` and by `--blitnoi.cache.backend`;
- every default reproduces Streamlit's behavior.
"""

import re
from typing import Any

_NAME = re.compile(r"blitnoi\.[a-z][a-z0-9]*\.[a-z][A-Za-z0-9]*")


def env_var(key: str) -> str:
    """The environment variable that sets an option, as Streamlit names
    them."""
    name = key.replace(".", "_")
    snake = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", snake)
    return f"STREAMLIT_{snake.upper()}"


def option(
    key: str,
    default: Any,
    option_type: type,
    *,
    scriptable: bool = False,
    sensitive: bool = False,
    multiple: bool = False,
) -> tuple[str, tuple[Any, type, bool, bool, bool, str]]:
    """An entry of `OPTIONS`, in the form of Streamlit's options."""
    if not _NAME.fullmatch(key):
        raise ValueError(f"{key!r} is not of the form blitnoi.<section>.<option>")
    return key, (default, option_type, scriptable, sensitive, multiple, env_var(key))


# key: (default, type, scriptable, sensitive, multiple, environment variable),
# as in `_config_options`. Each extension adds its options with `option()`.
OPTIONS: dict[str, tuple[Any, type, bool, bool, bool, str]] = dict(
    [
        # Page margins (docs/specs/speci_issue_6336.md), left and right:
        # "auto", a number of pixels, or a length in px or rem. They shape
        # the page Blitnoï serves, so a script cannot set them. Top and
        # bottom are Streamlit's theme.paddingTop and theme.paddingBottom.
        option("blitnoi.layout.marginLeft", "auto", str),
        option("blitnoi.layout.marginRight", "auto", str),
        # The density (docs/specs/speci_issue_6867.md): "comfortable",
        # Streamlit's spacing, or "compact", which halves the gaps between
        # elements and trims the paddings of Streamlit's containers, as a
        # style of the page Blitnoï serves; a script cannot set it.
        option("blitnoi.layout.density", "comfortable", str),
        # A run under way (docs/specs/speci_issue_10126.md): the opacity of
        # what the run has not sent again yet, from 0 to 1, and how long
        # after the run starts it fades, in seconds, Streamlit's 0.33 and
        # 0.5 by default; the indicator of the toolbar, "running-man",
        # Streamlit's, "spinner" or "none". They shape the page Blitnoï
        # serves, so a script cannot set them.
        option("blitnoi.ui.staleOpacity", 0.33, float),
        option("blitnoi.ui.staleDelay", 0.5, float),
        option("blitnoi.ui.runningIndicator", "running-man", str),
        # The app installed on a home screen (docs/specs/speci_issue_16157.md):
        # the name it is installed under, which serves a web app manifest,
        # none by default; its short name, under the icon, the name unless
        # set; a description; the icon, a PNG or an SVG, relative to the
        # script's directory; the colors of the browser's frame and of the
        # splash screen; and how it opens: "standalone", "fullscreen",
        # "minimal-ui" or "browser". They shape the page Blitnoï serves, so a
        # script cannot set them.
        option("blitnoi.manifest.name", "", str),
        option("blitnoi.manifest.shortName", "", str),
        option("blitnoi.manifest.description", "", str),
        option("blitnoi.manifest.icon", "", str),
        option("blitnoi.manifest.themeColor", "", str),
        option("blitnoi.manifest.backgroundColor", "", str),
        option("blitnoi.manifest.display", "standalone", str),
        # The page's metadata (docs/specs/speci_issue_7648.md), which search
        # engines and link previews read, none by default: the page's title
        # for them; a description; the app's public address, canonical, which
        # an image file of the app needs; the preview image, an address or a
        # file relative to the script's directory; the site's name; the
        # author; the instructions to robots, such as "noindex". They shape
        # the page Blitnoï serves, so a script cannot set them.
        option("blitnoi.meta.title", "", str),
        option("blitnoi.meta.description", "", str),
        option("blitnoi.meta.url", "", str),
        option("blitnoi.meta.image", "", str),
        option("blitnoi.meta.siteName", "", str),
        option("blitnoi.meta.author", "", str),
        option("blitnoi.meta.robots", "", str),
        # Grids (docs/specs/speci_issue_11101.md): the defaults of
        # bn.ext.grid's columns, row_height in pixels, and breakpoint, the
        # width in pixels under which the tiles stack.
        option("blitnoi.layout.gridColumns", 12, int),
        option("blitnoi.layout.gridRowHeight", 80, int),
        option("blitnoi.layout.gridBreakpoint", 640, int),
        # Native asyncio (docs/specs/speci_issue_8488.md): a script may
        # await at top level, and an async callable given to a Streamlit API
        # runs on the session's loop. False restores the baseline, where
        # top-level await is a syntax error and an async callable never runs.
        option("blitnoi.runner.nativeAsyncio", True, bool),
        option("blitnoi.runner.currentEventLoop", False, bool),
        # `import streamlit` gives Blitnoï in the process that serves the app
        # (docs/specs/streamlit_imports.md): the packages of components, and
        # scripts written for Streamlit, run on it. False keeps the real
        # Streamlit, where it is installed, and refuses a script that
        # imports it.
        option("blitnoi.runner.streamlitAlias", True, bool),
        # Form validation (docs/specs/speci_issue_7165.md, FR-15): a red
        # asterisk after the visible label of a widget with `required`.
        # Only such widgets show it, so the default changes no Streamlit
        # script.
        option("blitnoi.forms.showRequiredMarker", True, bool),
        # Uploads on disk (docs/specs/speci_issue_904.md): the directory in
        # which the server makes its private upload directory; the system's
        # temporary directory when empty.
        option("blitnoi.uploads.directory", "", str),
        # Megabytes above which an upload goes to disk as it arrives, in a
        # session whose script used on_disk; -1 never, 0 always.
        option("blitnoi.uploads.spoolThreshold", 1, int),
        # Whether every session's uploads go to disk, ambient and off by
        # default (the spec's C-3).
        option("blitnoi.uploads.spoolAllSessions", False, bool),
        # Upload quotas: the megabytes and the files a session's uploads
        # hold, those under way included, and the megabytes of every
        # session's; 0 for no limit. A session holds ten of the largest
        # files, and as many files as it may upload at once.
        option("blitnoi.uploads.maxSessionSize", 2000, int),
        option("blitnoi.uploads.maxSessionFiles", 10000, int),
        option("blitnoi.uploads.maxTotalSize", 0, int),
        # Files in object storage (docs/specs/speci_issue_10827.md): the parts
        # an upload goes to its destination in, in megabytes, and how many go
        # at once; whether removing a file from its uploader deletes its
        # object; presigned URLs for stored downloads and media, and their
        # expiry in seconds; the time limit of each request, in seconds.
        option("blitnoi.storage.uploadChunkSize", 8, int),
        option("blitnoi.storage.uploadConcurrency", 2, int),
        option("blitnoi.storage.deleteOnRemove", True, bool),
        option("blitnoi.storage.presignDownloads", False, bool),
        option("blitnoi.storage.presignExpiry", 3600, int),
        option("blitnoi.storage.timeout", 30.0, float),
        # Overload (docs/specs/overload.md): how long a run may wait for
        # its turn, in seconds, and how many sessions the server holds,
        # before it turns new sessions away; 0 turns none away, as
        # Streamlit turns none away.
        option("blitnoi.overload.maxWait", 0.0, float),
        option("blitnoi.overload.maxSessions", 0, int),
        # A shared cache (docs/specs/speci_issue_5849.md): "memory", the local
        # cache, "redis", or "custom", the manager that storageManager
        # ("package.module:factory") returns; the Redis server, and the
        # authorities its certificate is checked against; the app's
        # namespace in the store; the keys that sign entries, the first
        # signing, and whether unsigned entries are read; how long each
        # operation may take, and how long a failing store is bypassed, in
        # seconds; the functions kept in memory.
        option("blitnoi.cache.backend", "memory", str),
        option("blitnoi.cache.storageManager", "", str),
        option("blitnoi.cache.redisUrl", "", str, sensitive=True),
        option("blitnoi.cache.redisCaFile", "", str),
        # The bucket of the "objectstore" backend; its credentials come from
        # the provider's environment, never from an option.
        option("blitnoi.cache.objectStoreUrl", "", str),
        option("blitnoi.cache.namespace", "", str),
        option("blitnoi.cache.signingKey", "", str, sensitive=True),
        option("blitnoi.cache.allowUnsignedEntries", False, bool),
        option("blitnoi.cache.timeout", 2.0, float),
        option("blitnoi.cache.retryInterval", 30.0, float),
        # How long a replica keeps a copy of each entry, in seconds; 0 for none.
        option("blitnoi.cache.localTtl", 0.0, float),
        option("blitnoi.cache.exclude", [], list, multiple=True),
        # Where `persist="disk"` keeps its entries (docs/specs/speci_issue_3018.md,
        # FR-1): a folder, `~` expanded, relative to the working directory;
        # empty for Streamlit's ~/.streamlit/cache.
        option("blitnoi.cache.persistDir", "", str),
        # Shared state (docs/specs/speci_issue_10067.md): "memory", the
        # process, or "redis", with the cache's URL, namespace and key unless
        # given; the shortest time between two reruns a session gets from
        # it, and the longest a lock's lease lasts without renewal, in
        # seconds.
        option("blitnoi.serverstate.backend", "memory", str),
        option("blitnoi.serverstate.redisUrl", "", str, sensitive=True),
        option("blitnoi.serverstate.namespace", "", str),
        option("blitnoi.serverstate.signingKey", "", str, sensitive=True),
        option("blitnoi.serverstate.minRerunInterval", 0.1, float),
        option("blitnoi.serverstate.lockTimeout", 30.0, float),
        # Background tasks (docs/specs/speci_issue_6687.md): the tasks one
        # session and the server may run at once, 0 for no cap and for
        # sixteen per core, the shortest time between two reruns a session
        # gets from its tasks, and how long a cancelled task keeps its place
        # while its function will not stop, in seconds.
        option("blitnoi.tasks.maxPerSession", 8, int),
        option("blitnoi.tasks.maxTotal", 0, int),
        option("blitnoi.tasks.minRerunInterval", 0.1, float),
        option("blitnoi.tasks.cancelGrace", 30.0, float),
        option("blitnoi.tasks.defaultTimeout", 0.0, float),
        # In-app snapshots (docs/specs/speci_issue_611.md): sessions keep the
        # messages of their page, which bn.ext.export.snapshot() needs.
        option("blitnoi.export.inAppSnapshots", False, bool),
        # PDF and PNG exports (docs/specs/speci_issue_11832.md): the browser
        # that renders them, "chromium", "chrome", "msedge" or a path; then
        # the renders a running app makes at once, and whether a render from
        # a running app fetches what the page loads from elsewhere.
        option("blitnoi.export.browser", "chromium", str),
        # Whether the browser runs in its sandbox, which systems without
        # unprivileged user namespaces, and containers run as root, lack.
        option("blitnoi.export.browserSandbox", True, bool),
        option("blitnoi.export.maxRenders", 2, int),
        option("blitnoi.export.renderRemoteContent", False, bool),
        # Internationalization (docs/specs/speci_issue_1353.md): where the
        # gettext catalogs are, relative to the main script's folder, and
        # their domain.
        option("blitnoi.i18n.localeDir", "locales", str),
        option("blitnoi.i18n.domain", "messages", str),
        # The locale messages fall back to, and the language of the msgids.
        option("blitnoi.i18n.defaultLocale", "en", str),
        # The app's locales, in order; empty for those its catalogs have.
        option("blitnoi.i18n.locales", [], list, multiple=True),
        # The query parameter that carries the locale; empty for none.
        option("blitnoi.i18n.queryParam", "", str),
        # Whether the page Blitnoï serves declares its locale in <html lang>.
        option("blitnoi.i18n.setHtmlLang", False, bool),
        # Whether the page of a locale written from right to left declares
        # dir="rtl" too; needs setHtmlLang (docs/specs/speci_issue_552.md).
        option("blitnoi.i18n.setHtmlDir", False, bool),
        # Whether the built-in texts Blitnoï can reach are translated.
        option("blitnoi.i18n.translateBuiltins", False, bool),
        # Whether messages without a translation are logged.
        option("blitnoi.i18n.warnMissingTranslations", False, bool),
        # Browser storage (docs/specs/speci_issue_5105.md): whether
        # bn.ext.local_storage and bn.ext.cookies may be used; whether every
        # browser sends its snapshot as it connects, which is otherwise once
        # a run used local storage; the app's namespace in local storage,
        # its own ID when empty; the largest value, and the most the app
        # keeps, in bytes; the defaults of a cookie's secure and samesite.
        option("blitnoi.clientstorage.enabled", True, bool),
        option("blitnoi.clientstorage.preload", False, bool),
        option("blitnoi.clientstorage.appId", "", str),
        option("blitnoi.clientstorage.maxValueBytes", 1048576, int),
        option("blitnoi.clientstorage.maxTotalBytes", 4194304, int),
        option("blitnoi.clientstorage.cookieSecure", True, bool),
        option("blitnoi.clientstorage.cookieSameSite", "lax", str),
        # The server's own life (docs/specs/speci_issue_7688.md, FR-6): a
        # section of Blitnoï's, distinct from Streamlit's `server` (K-2).
        # After how many seconds without a session, parked ones included,
        # the server stops as on SIGTERM; 0 for never.
        option("blitnoi.server.exitWhenIdle", 0.0, float),
        # The runtime behind a gateway (docs/specs/gateway_contract.md, §3
        # and §4): the gateway's Ed25519 public keys, PEM text or the path
        # of a file; the issuer and audience its assertions carry; the
        # header that carries them; whether a request without one is refused,
        # on by default once a key is set; where st.login() and st.logout()
        # send a viewer; the control endpoint's bearer token, which no flag
        # may set; and the file the server writes its address to.
        option("blitnoi.gateway.publicKey", "", str),
        option("blitnoi.gateway.issuer", "", str),
        option("blitnoi.gateway.audience", "", str),
        option("blitnoi.gateway.header", "X-Blitnoi-Assertion", str),
        option("blitnoi.gateway.required", True, bool),
        option("blitnoi.gateway.loginUrl", "", str),
        option("blitnoi.gateway.logoutUrl", "", str),
        option("blitnoi.gateway.controlToken", "", str, sensitive=True),
        option("blitnoi.gateway.readyFile", "", str),
        # Who opened which app, and the app's own events, on the logger
        # `blitnoi.audit` (docs/specs/gateway_contract.md, §5).
        option("blitnoi.audit.enabled", False, bool),
        # Serve the page cross-origin isolated (COOP and COEP headers), so
        # the session frontend can share memory with the worker holding its
        # socket and paint a reply in the frame that follows the click
        # (docs/specs/ui-latency.md). Cross-origin iframes without an
        # embedder policy of their own then no longer load.
        option("blitnoi.protocol.crossOriginIsolation", False, bool),
        # The response headers that protect the viewers (docs/security.md):
        # the pages that may show the app in a frame, as the sources of the
        # Content-Security-Policy's frame-ancestors, the app's own origin
        # by default, to which the origins of client.allowedOrigins are
        # added; "*" lets any page, as Streamlit does. HSTS: how many seconds
        # a browser keeps to HTTPS, sent over HTTPS only, 0 (none) by
        # default; and whether the subdomains of the host keep to it too.
        option("blitnoi.security.frameAncestors", ["'self'"], list, multiple=True),
        option("blitnoi.security.hstsMaxAge", 0, int),
        option("blitnoi.security.hstsIncludeSubDomains", False, bool),
        option("blitnoi.protocol.cachePolicy", "private", str),
        option("blitnoi.protocol.cacheMaxAge", 300, int),
        option("blitnoi.protocol.localMediaMaxBytes", 67108864, int),
        # Process-wide disk admission for immutable server media captures,
        # including captures in progress and sources retained by responses/caches.
        option("blitnoi.protocol.mediaSnapshotMaxBytes", 1073741824, int),
        # How many bytes of a session's media a durable checkpoint carries, so
        # a restored page shows them before its runtime is rebuilt; 0 for none.
        option("blitnoi.protocol.checkpointMediaMaxBytes", 16777216, int),
        # Administrative limits of the protocol (docs/session-protocol.md):
        # what Welcome advertises to browsers, and the process budgets. Set at
        # startup; the server validates bounds and consistency.
        option("blitnoi.protocol.creditBytes", 262144, int),
        option("blitnoi.protocol.frameBytes", 65536, int),
        option("blitnoi.protocol.snapshotBytes", 33554432, int),
        option("blitnoi.protocol.ackDelayMs", 8, int),
        option("blitnoi.protocol.pendingCommands", 128, int),
        option("blitnoi.protocol.pendingCommandBytes", 2097152, int),
        option("blitnoi.protocol.maxNodes", 20000, int),
        option("blitnoi.protocol.maxPathDepth", 64, int),
        option("blitnoi.protocol.stateBytes", 268435456, int),
        option("blitnoi.protocol.logBytes", 2097152, int),
        option("blitnoi.protocol.logAgeMs", 30000, int),
        option("blitnoi.protocol.outcomeAgeMs", 120000, int),
        option("blitnoi.protocol.effectAgeMs", 30000, int),
        option("blitnoi.protocol.effectBytes", 2097152, int),
        option("blitnoi.protocol.pendingEffects", 1024, int),
        option("blitnoi.protocol.inlineBytes", 16384, int),
        option("blitnoi.protocol.contentBytes", 536870912, int),
        option("blitnoi.protocol.contentEntries", 1000000, int),
        option("blitnoi.protocol.memoryBytes", 2147483648, int),
        option("blitnoi.protocol.chunkRetainedBytes", 16777216, int),
        option("blitnoi.protocol.chunkWorkers", 16, int),
        option("blitnoi.protocol.updateBatchSize", 4096, int),
        option("blitnoi.protocol.updateBatchDelayMs", 8, int),
        option("blitnoi.protocol.updateKeepDelayMs", 100, int),
        option("blitnoi.protocol.ackTimeoutSecs", 30, int),
        option("blitnoi.protocol.commandRatePerSec", 50, int),
        # Durable sessions (docs/specs/speci_issue_6602.md): how long a
        # session waits for its browser, in seconds, Streamlit's
        # server.disconnectedSessionTTL unless set; "memory", the process,
        # or "store", where a parked session goes after evictAfter seconds;
        # the store, the cache's when empty, its namespace and signing keys,
        # the cache's when empty; the largest state that goes, in bytes;
        # and whether a value that cannot go raises rather than warns.
        option("blitnoi.sessions.disconnectedTtl", 120.0, float),
        option("blitnoi.sessions.backend", "memory", str),
        option("blitnoi.sessions.evictAfter", 0.0, float),
        option("blitnoi.sessions.storeUrl", "", str, sensitive=True),
        option("blitnoi.sessions.namespace", "", str),
        option("blitnoi.sessions.signingKey", "", str, sensitive=True),
        option("blitnoi.sessions.maxStateBytes", 33554432, int),
        option("blitnoi.sessions.strict", False, bool),
        # Expired sessions (docs/specs/speci_issue_1628.md): the text of a
        # toast shown at the start of the first run of a session that
        # replaces one its browser named, gone since; none when empty.
        option("blitnoi.sessions.expiredNotice", "", str),
        # Signing in with managed passwords and a directory
        # (docs/specs/speci_issue_8518.md, FR-27): the providers in use,
        # "password" and "ldap", none by default, which leaves all of this
        # inert; the gate, which refuses everything but the sign-in pages to
        # a visitor who has not signed in, and the path prefixes it lets
        # through; how long a sign-in lasts, and how often a connected
        # session's is checked, in seconds; who may manage accounts; the
        # failures before a username is throttled, the first refusal's
        # length in seconds, and the attempts a minute from one address;
        # what the sign-in page shows above and below its heading; and
        # whether it lists the OpenID Connect providers of [auth].
        option("blitnoi.auth.providers", [], list, multiple=True),
        option("blitnoi.auth.required", False, bool),
        option("blitnoi.auth.publicPaths", [], list, multiple=True),
        option("blitnoi.auth.sessionTtl", 2592000.0, float),
        option("blitnoi.auth.recheckInterval", 300.0, float),
        option("blitnoi.auth.adminRoles", ["admin"], list, multiple=True),
        option("blitnoi.auth.maxAttempts", 5, int),
        option("blitnoi.auth.lockoutTime", 60.0, float),
        option("blitnoi.auth.maxAttemptsPerAddress", 30, int),
        option("blitnoi.auth.title", "", str),
        option("blitnoi.auth.message", "", str),
        option("blitnoi.auth.showOidcProviders", True, bool),
        # The user store: "sqlite", a file, .blitnoi/users.db beside the main
        # script unless url names another, "sql", a database SQLAlchemy
        # reaches, or "custom", the store that store
        # ("package.module:factory") returns; the password policy, a minimum
        # length and a list of common passwords; Argon2id's memory in KiB and
        # passes, and the hashes that run at once; how long an invitation
        # and a reset link work, in seconds.
        option("blitnoi.users.backend", "sqlite", str),
        option("blitnoi.users.url", "", str, sensitive=True),
        option("blitnoi.users.store", "", str),
        option("blitnoi.users.minLength", 12, int),
        option("blitnoi.users.denyCommon", True, bool),
        option("blitnoi.users.hashMemory", 19456, int),
        option("blitnoi.users.hashTime", 2, int),
        option("blitnoi.users.maxConcurrentHashes", 4, int),
        option("blitnoi.users.inviteTtl", 604800.0, float),
        option("blitnoi.users.resetTtl", 3600.0, float),
        # The directory: one URL or several, tried in order; StartTLS on an
        # ldap:// URL, and whether a connection in clear is allowed; a PEM
        # file of authorities, the system's when empty; the time limit of
        # the connection and of each operation, in seconds; the service
        # account, the base and the filter of search-then-bind, or the
        # template of direct bind; the attributes st.user's keys come from;
        # where and how groups are searched, memberOf when empty, and
        # whether nested groups are followed; the roles groups map to; the
        # group an entry must be in; and how often a signed-in viewer is
        # looked up again, in seconds.
        option("blitnoi.ldap.url", "", str),
        option("blitnoi.ldap.startTls", False, bool),
        option("blitnoi.ldap.allowPlaintext", False, bool),
        option("blitnoi.ldap.caFile", "", str),
        option("blitnoi.ldap.timeout", 5.0, float),
        option("blitnoi.ldap.bindDn", "", str),
        option("blitnoi.ldap.bindPassword", "", str, sensitive=True),
        option("blitnoi.ldap.userBase", "", str),
        option("blitnoi.ldap.userFilter", "(uid={username})", str),
        option("blitnoi.ldap.userDnTemplate", "", str),
        option(
            "blitnoi.ldap.attributes", {"name": "displayName", "email": "mail"}, dict
        ),
        option("blitnoi.ldap.groupBase", "", str),
        option("blitnoi.ldap.groupFilter", "(member={dn})", str),
        option("blitnoi.ldap.nestedGroups", False, bool),
        option("blitnoi.ldap.roleMap", {}, dict),
        option("blitnoi.ldap.requiredGroup", "", str),
        option("blitnoi.ldap.refreshInterval", 3600.0, float),
        # Observability (docs/specs/speci_issue_9159.md, FR-1): the run
        # metrics on /_stcore/metrics; the traces of runs, through
        # OpenTelemetry; the log's format, "text" or "json"; and the bearer
        # token the metrics endpoint then requires, which no flag may set
        # (FR-25). Read once, at startup.
        option("blitnoi.observability.metrics", False, bool),
        option("blitnoi.observability.tracing", False, bool),
        option("blitnoi.observability.logFormat", "text", str),
        option("blitnoi.observability.metricsToken", "", str, sensitive=True),
        # The 3D viewer of pythonocc shapes (docs/specs/occ_viewer.md): the
        # bytes the process keeps meshes in (FR-18), and the triangles a
        # model may have (FR-20).
        option("blitnoi.occviewer.meshCacheBytes", 256 * 1024 * 1024, int),
        option("blitnoi.occviewer.maxTriangles", 5_000_000, int),
    ]
)

# Options Blitnoï had and removed, with what replaces them: setting one stops
# the server, rather than the warning an unknown option gets, so that a
# deployment does not run believing it still applies.
REMOVED: dict[str, str] = {
    "blitnoi.protocol.enabled": (
        "Blitnoï 0.25.0 removed Streamlit's protocol and bundle: it serves its "
        "session protocol only (docs/session-protocol.md)."
    ),
    "blitnoi.sessions.resumeAcrossVersions": (
        "Blitnoï 0.25.0 resumes a session only in the version of the app and "
        "of its frontend that saved it (docs/sessions.md)."
    ),
    "blitnoi.sessions.resumeOnReload": (
        "Blitnoï 0.25.0 removed the resume cookie: a reloaded page resumes its "
        "session by itself (docs/sessions.md)."
    ),
}


def removed(key: str, where: str) -> SystemExit:
    """The error that a removed option, set in `where`, stops the server with."""
    return SystemExit(f"{key}, set in {where}, no longer exists. {REMOVED[key]}")
