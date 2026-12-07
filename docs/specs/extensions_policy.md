# Blitnoï extensions policy

| | |
|---|---|
| Scope | Every feature Blitnoï adds on top of Streamlit, and every specification in `docs/specs/` |
| Status | Draft, for review. §5 amended on 2026-10-03: the frontend is built from Streamlit's sources ([A session protocol of our own](session_protocol.md)) |
| Date | 2026-09-12, amended 2026-10-03 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |

---

## 1. Purpose

The first ten feature specifications (issues 611, 875, 904, 1353, 5370, 5849,
6336, 7165, 8488 and 8563, the last now retired) were written independently. They made different
choices on three questions every extension has to answer:

1. **Where the new API lives:** new parameters on `st.*` commands,
   `blitnoi.ext.*`, `st.i18n`, or `blitnoi.export`.
2. **How the new configuration options are named:** `accessibility.*`,
   `[layout]`, `blitnoi.*`, `i18n.*`, `export.*`, or `runner.nativeAsyncio`.
3. **How far an extension may depart from the unchanged Streamlit frontend:**
   patching the bundle, injecting into `index.html`, or shipping a component.

This document settles those questions. A specification that disagrees with it
must either be changed, or state the exception and the reason for it.

---

## 2. The governing rule

**P-1. Streamlit scripts are unaffected.** A script that works on Streamlit
1.63 must run, render and behave for its users on Blitnoï exactly as it does on
Streamlit, whether or not Blitnoï's extensions exist, but for the name the
page shows (P-4). Every rule below follows from this one.

**P-2. Extensions are inert until they are used.** An extension is used when a
script calls a new command or passes a new parameter, or when the deployment
sets a new configuration option. Until then:

- the protobufs a run produces are byte-identical to Streamlit's, but for
  the name the page shows (P-4); how they then travel to the browser is
  Tier 4's;
- the `index.html` it serves is byte-identical to the pinned bundle's, but
  for its title (P-4) and the reload script of Tier 1's exception, and the
  favicon it links is Blitnoï's (P-4);
- no new log line, warning or file appears.

**P-3. Ambient extensions.** An ambient extension changes the environment a
script runs in without the script asking for it. Examples are an event loop
kept for each session (8488) and uploads written to disk above a size
threshold (904). An ambient extension may be on by default only if:

- its specification lists every difference a script could observe, and shows
  that none of them can change the outcome of a valid Streamlit script;
- parity scenarios in `tests/test_streamlit_parity.py` cover each of those
  differences;
- a `blitnoi.*` option (§4) turns it off, restoring Streamlit's behavior.

Otherwise it is off by default and turned on by configuration.

**P-4. The page names Blitnoï.** Where the page names Streamlit, the
framework that serves it, it names Blitnoï. This is the one difference from
Streamlit that is always on, and it covers what the page shows, and what
Blitnoï says of itself elsewhere:

- **The app's frame**, through the `brand-*` patches (§5, Tier 3): the
  page's title until the app gives it one, the version line of the main
  menu, with Blitnoï's version (`EnvironmentInfo.blitnoi_version`; Streamlit's
  API version stays in `streamlit_version`), the connection state, and the
  dialogs of a lost connection, which say to run `blitnoi run`, the
  offer to install the skills for AI agents, which installs Blitnoï's
  (`blitnoi skills`), and the file a screencast is saved to,
  `blitnoi-<script>-<date>.webm`. The Deploy
  button is hidden: it offers Streamlit Community Cloud, where the app would
  run on Streamlit.
- **The favicon**: Blitnoï's icon (`docs/assets/blitnoi-icon.svg`, rendered
  by `scripts/render-icons.py` to `frontend/favicon.png`), until the app
  gives its own with `page_icon`. Both bundles carry it, and so do the
  snapshots of `blitnoi export` and the home-screen icon of a page without a
  manifest icon.
- **The messages of the framework's own errors**, those of
  `streamlit.errors.Error` and its subclasses, `MessageSizeError` included,
  as the page shows them: `blitnoi._branding.blitnoized` puts Blitnoï where
  Streamlit names itself, "Streamlit's" included, `blitnoi <command>` where
  a message tells to run `streamlit <command>`, and `blitnoi[<extra>]` where
  it tells to install `streamlit[<extra>]` and Blitnoï has the extra. The
  error itself keeps Streamlit's message, which a script reads with
  `str()`; the errors a script raises keep theirs. The docstrings of the
  framework's objects that `st.help` shows follow the same rule: `help()`
  gives Streamlit's text, and the page names Blitnoï.
- **What Blitnoï says of itself elsewhere**: `blitnoi version` and
  `blitnoi --version` print Blitnoï's version, then that of the Streamlit
  API it has (`st.__version__`); the demo of `blitnoi hello` welcomes to
  Blitnoï; the agent API's document is the "Blitnoï agent API", and its MCP
  server's `serverInfo` is `blitnoi` with Blitnoï's version; a bundle
  without `--icon` takes Blitnoï's icon.
- **What keeps Streamlit's name**: what Streamlit's company provides, which
  the page links to or offers (Streamlit Cloud and Community Cloud, the
  documentation, the bug tracker), the `:streamlit:`
  logo a script writes in Markdown, the `streamlit` package where an import
  names it, and the names of the API and of the protocol, such as
  `StreamlitAPIException`, `st.__version__`, the `/_stcore/` paths, the
  `_streamlit_*` cookies, the `streamlit-*` classes of the page, the
  agent API's `x-streamlit-*` fields, and `.streamlit/config.toml`. The
  terminal's logs stay Streamlit's.

The name is part of what Blitnoï is to show. The parity tests and
`compat/run_e2e.py` compare Blitnoï with Streamlit held to the same rule,
`compat/blitnoized_streamlit.py`: a page that names Streamlit where Blitnoï's
should name Blitnoï, or the other way round, fails as any other difference.
A Streamlit upgrade ports the messages as they are, and re-ports the
`brand-*` patches with the others.

---

## 3. Where the API lives

**A-1. A new capability of an existing command is a keyword-only parameter
on that command.**
- It goes after all of Streamlit's parameters.
- Its default reproduces Streamlit exactly (P-2).
- It is never positional, so it cannot shift Streamlit's arguments.
- Examples: `required` and `validator` (7165),
  `sparsify` (5370), `on_disk` (904), `margin_left` and `margin_right` on
  `st.set_page_config` (6336).

**A-2. New commands, widgets, helper functions and modules live under
`blitnoi.ext`.**
- With `import blitnoi as bn`, that is `bn.ext.*`.
- Blitnoï never adds a new top-level name to the `st` namespace, because
  Streamlit may later add the same name with another meaning. Neither `ext`
  nor `i18n` exists in Streamlit 1.63.
- Examples: `bn.ext.image_annotator` (875), `bn.ext.i18n` (1353),
  `bn.ext.export.snapshot` (611).

**A-3. Blitnoï's own objects may gain attributes.** New methods or properties
on the objects Blitnoï returns are allowed, and follow A-4:
- the testing API, such as `AppTest.export()` and `.alt` on element
  wrappers;
- new types that extension parameters return, such as `DiskUploadedFile`
  (904). The policy does not dictate how such a type relates to Streamlit's
  types: each specification decides that from its own need.

**A-4. Choosing a name.**
- Before choosing a name, check Streamlit 1.63, Streamlit's main branch, and
  its open specifications and pull requests.
- If Streamlit's maintainers have already proposed a name for the same
  feature, use it: this makes convergence (A-5) likely.
- Never reuse a name that already has another meaning on the same command.
  For example, `required` on `st.pills` and `st.segmented_control` already
  has Streamlit's meaning.

**A-5. Convergence with Streamlit.** Blitnoï is never redundant with
Streamlit: what Streamlit does is Streamlit's, as it does it, and an
extension keeps only what Streamlit does not do and is worth having. When a
baseline upgrade brings a Streamlit feature equivalent to all or part of a
Blitnoï extension:
- Blitnoï adopts Streamlit's name and semantics.
- The part of the extension Streamlit now covers is removed at that upgrade,
  with no alias (decided on 2026-10-12, for a pre-alpha that keeps one way
  to do each thing). The release notes give the replacement.
- If Streamlit ships the same name with different semantics, Streamlit's
  meaning wins at the upgrade (P-1).
- What remains of the extension keeps its names, unless they now clash with
  Streamlit's.

**A-6. Signatures.**
- The signature parity check has an explicit allowlist of the extension
  parameters of each command, taken from the specifications. Any other
  difference fails the check.
- Every docstring marks extension parameters and commands as
  "Blitnoï extension". The objects of Streamlit's API have Streamlit's
  docstrings, generated from the pinned release
  (`scripts/generate-streamlit-docstrings.py`), followed by a "Blitnoï
  extensions" section with an entry for each parameter or behavior Blitnoï
  adds (`blitnoi/_docs.py`). A test fails for an extension parameter without
  its entry.

**A-7. Portability.**
- A script that uses an extension fails on Streamlit, with a `TypeError` for
  an unknown parameter or an `AttributeError` for `bn.ext`.
- The documentation gives one pattern for scripts that must run on both:
  test `hasattr(st, "ext")` and use the extension only then.

**A-8. Command line.**
- The `blitnoi` command may gain subcommands whose names are not Streamlit
  CLI commands. The names Streamlit 1.63 uses are `help`, `version`, `docs`,
  `hello`, `run`, `cache`, `config`, `activate`, `test`, `skills` and
  `init`.
- Subcommands with Streamlit's names keep Streamlit's meaning.
- Example: `blitnoi export` (611).

**A-9. Errors.**
- Invalid use of an extension raises `StreamlitAPIException`, like
  Streamlit's own API errors, with a stable `error_id` in the existing
  kebab-case convention.
- An error message never suggests the parameter exists on Streamlit.

**A-10. HTTP endpoints.**
- Blitnoï's own endpoints live below `/_blitnoi/`, under
  `server.baseUrlPath`, never below Streamlit's prefixes (`/_stcore/`,
  `/media/`, `/component/`, `/static/`, `/app/static/`, `/auth/`).
- Example: `/_blitnoi/cookies` (5105), the first.

---

## 4. Configuration options

**K-1. Every Blitnoï-only option lives under `blitnoi.`**
- Names take the form `blitnoi.<section>.<option>`, written in `config.toml`
  as a `[blitnoi.<section>]` table.
- Section names are one lowercase word; option names are camelCase, as in
  Streamlit.
- The sections in use are `accessibility`, `audit`, `auth`, `cache`,
  `export`, `gateway`, `i18n`, `layout`, `ldap`, `manifest`,
  `observability`, `runner`, `ui`, `uploads` and `users`. New sections are
  added as needed.

**K-2. Blitnoï never adds options to Streamlit's sections** (`server`,
`client`, `runner`, `theme`, `ui`, `browser`, and so on). Streamlit may add
an option with the same name later.

**K-3. Environment variables and flags follow Streamlit's rules.**
- They are derived from the option name exactly as for Streamlit's options:
  `blitnoi.cache.backend` is set by `STREAMLIT_BLITNOI_CACHE_BACKEND` and by
  `--blitnoi.cache.backend`.
- Sensitive options (credentials, signing keys, URLs that contain secrets)
  cannot be set by a flag, as Streamlit already enforces.

**K-4. Defaults, reading and runtime setting.**
- Every default reproduces Streamlit's behavior (P-2).
- Options are readable with `st.get_option`.
- `st.set_option` follows Streamlit's rules on which options can change at
  runtime.

**K-5. Portability.** Streamlit reports a `[blitnoi.*]` table in `config.toml`
as "not a valid config option" and ignores it. The documentation says so.

Options named in the first ten specifications, renamed under this policy:

| Spec | Before | After |
|---|---|---|
| 904 | `blitnoi.uploadSpoolThreshold` | `blitnoi.uploads.spoolThreshold` |
| 8488 | `runner.nativeAsyncio` | `blitnoi.runner.nativeAsyncio` |
| 6336 | `layout.marginTop`, `layout.marginBottom`, … | `blitnoi.layout.marginTop`, `blitnoi.layout.marginBottom`, … |
| 1353 | `i18n.*` | `blitnoi.i18n.*` |
| 611 | `export.inAppSnapshots` | `blitnoi.export.inAppSnapshots` |
| 5849 | options in a `[blitnoi]` table | `blitnoi.cache.*` |
| 7165 | any option the spec defines | `blitnoi.forms.*` |

---

## 5. The frontend

**F-1. Principle.**
- Blitnoï builds its frontend from Streamlit's sources at the pinned
  release, with a series of patches of its own, and serves that build.
- What Blitnoï keeps from Streamlit is the script, the rendering and the
  behavior: for anything a Streamlit script can produce, the page must look
  and behave as Streamlit's does (P-1).
- What lies beneath, the connection, the protocol, the page tree, the
  server and the build, is Blitnoï's to redesign, for security and
  performance (Tier 4).
- An extension uses the lowest of the five tiers below that meets its need,
  and its specification says which tier and why.

### Tier 0: data the unchanged frontend already understands

The extension changes only what the server sends, within formats the stock
frontend already interprets:
- existing proto fields;
- content formats the frontend renders, such as a Vega-Lite `description`,
  a Mermaid `accTitle`, or the Styler CSS of `st.table`;
- behavior that lives entirely on the server.

This is the preferred tier.

### Tier 1: additions to the page Blitnoï serves

The extension adds to the `index.html` Blitnoï serves: a `<style>` element,
attributes on `<html>` such as `lang`, or `<link>` and `<meta>` elements of
the head, such as those of the web app manifest (16157). It follows these
rules:

- The addition is present only when a `blitnoi.*` option asks for it (P-2).
- A `<link>` names only a path the server itself serves, below `_blitnoi/`
  (A-10), or the app's own public address (the canonical link of 7648),
  never a resource to load from elsewhere.
- The page's `<title>` may be the one an option gives (7648): crawlers read
  it; the frontend still sets the tab's title as the app asks.
- A style may set custom properties on `:root`, named `--blitnoi-*`, which
  a Tier 3 patch reads with the bundle's own value as fallback (10126).
- CSS selectors use only `data-testid` attributes and Streamlit's `stXxx`
  class names. They never use the generated `st-emotion-cache-*` classes.
- Tests run every selector against the pinned bundle. A selector that
  matches nothing fails the build, so each baseline upgrade surfaces broken
  selectors.
- The served app never gets a `<script>` element.
  - Exception: the artifacts written by `blitnoi export` (611) are not
    served apps. They carry their own `index.html` and may include the
    inline script and module rewriting they need.
  - Exception: the reload script, `RELOAD_ON_CHUNK_ERROR` in
    `crates/blitnoi-server/src/assets.rs`, always at the start of the head.
    It is not an extension but the page's resilience: a proxy that refuses
    part of the chunks of a first visit (a short request queue, a rate
    limit) leaves the page blank, and nothing in the app can recover, since
    the app has not started. It is held to these rules:
    - its text is constant, the same for every page and every request, and
      carries nothing from the request, the app or the viewer; a strict
      Content-Security-Policy allows it by its hash;
    - it touches neither the DOM Streamlit renders nor the browser's
      globals: it listens to load errors and reloads the page;
    - it acts only while the page starts, before the viewer's first click or
      key and within 30 seconds, so that a reload never loses a session, and
      at most three times a minute;
    - its tests refuse chunks in a browser, and check that the page comes
      back, that it stops reloading when a chunk never loads, and that a
      chunk refused after the viewer acted changes nothing.

### Pages of Blitnoï's own

A document Blitnoï serves that is not the app, such as the sign-in pages of
[8518](speci_issue_8518.md) (its C-6), is outside the tiers, which are about
the app's page. It is held to a stricter rule than Tier 1:

- It lives below `/_blitnoi/`, and exists only when a `blitnoi.*` option asks
  for it (P-2): 404 otherwise.
- **No script at all**, and no resource from elsewhere: plain HTML and an
  inline `<style>`, which work with JavaScript disabled. It looks like the
  app, and all it loads is the font of the app's theme, from the server
  itself, below `/_blitnoi/`.
- A `Content-Security-Policy` enforces both: `default-src 'none';
  style-src 'unsafe-inline'; font-src 'self'; form-action 'self';
  frame-ancestors 'none'; base-uri 'none'`.
- Its texts come from the catalogs of 1353, in the context `blitnoi`, and
  every value it shows is escaped.

### Tier 2: Blitnoï components

New UI, such as a new widget, ships as a components v2 component inside
Blitnoï's package (875):
- Its source lives in the repository and is built reproducibly.
- It makes no network access at runtime.
- It follows the theme through the variables that components receive.
- Its Python entry point lives under `bn.ext` (A-2).
- It may also be published as a standalone package for Streamlit.

### Tier 3: a patch to an element or a widget

This tier is for behavior inside an existing Streamlit element that no Tier 0
hook reaches. Examples are sparsified dataframes (5370), translated built-in
strings (1353), and invalid-field states (7165).

- **Applying the patches.**
  - The patches are ordinary diffs to Streamlit's TypeScript sources, kept in
    `frontend/patches/` with a `series` file that orders them.
  - The build fetches the sources of the pinned tag, verifies their
    checksum, applies the series and builds the bundle with a pinned Node.
  - A patch that no longer applies fails the build loudly. Each baseline
    upgrade re-ports the series.
  - Until the build from source lands, the existing patches on the minified
    bundle (`scripts/fetch-streamlit-frontend.py`) stay in force, under the
    same rules. *2026-11-24:* the build from source has landed, and is the
    only frontend from 0.25.0: the minified bundle, its patches and the
    fetch script are removed.
- **Patch size.** Each patch is minimal and documented: which specification
  needs it, which file it touches, and what it changes. It changes
  attributes, text or small pieces of logic, never the layout or styles of
  existing elements.
- **How the data travels.** Data reaches the patches in Blitnoï-only protobuf
  fields.
  - The vendored Streamlit `.proto` files stay unmodified.
  - The extension fields are declared in separate Blitnoï `.proto` files,
    under `crates/blitnoi-proto/proto/blitnoi/`. Each message there mirrors
    the Streamlit message it extends, and Blitnoï appends its encoding to
    the Streamlit message's encoding. Concatenating two encodings merges
    them on the wire.
  - Field numbers are in the range 1000–1999, recorded in one registry
    file, far above Streamlit's and outside protobuf's reserved
    19000–19999.
  - Blitnoï never adds members to a Streamlit `oneof`: an unknown member
    would leave an element without a type.
- **Harmless when unused.** The bundle's protobuf decoders skip unknown
  fields (verified in `protobuf.*.js`), so an unpatched frontend ignores the
  extension fields. And a patch whose field is absent must render exactly
  as the stock chunk does. The end-to-end comparison in `compat/run_e2e.py`
  runs against the patched bundle to verify this. *2026-11-24:* with the
  patched bundle gone, the browser tests compare the frontend with Streamlit
  and with a reference recorded from that bundle
  (`tests/test_session_differential_browser.py`).

### Tier 4: the infrastructure

This tier is for what the user of an app never sees: the transport, the
wire protocol, the page tree that the frontend keeps, how the page starts,
how payloads travel and are cached, and the server behind them. Blitnoï
redesigns it freely, for security and performance
([A session protocol of our own](session_protocol.md)).

- **Components are not part of it.** A Tier 4 patch never touches a file
  under `lib/src/components/elements` or `lib/src/components/widgets`; the
  build checks it. Those files change only by Tier 3 patches.
- **The components' contract is kept.** The page tree hands each component
  the same props as Streamlit's does: its protobuf message, a new object
  when it changes, and the run and fragment identities it reads.
- **The script's output is kept.** The server still produces Streamlit's
  deltas at Streamlit's positions; a Tier 4 layer works after them. The
  parity tests against Streamlit keep comparing that stream.
- **Behavior is kept.** Reruns, fragments, forms, callbacks, session state,
  query parameters and navigation behave as in Streamlit. A Tier 4 change
  that a viewer could notice is a bug, unless it removes a defect, such as
  a needless rerun on reconnect or a stale element left on the page; the
  specification says which.
- **Security is a goal of this tier,** not a side effect: each design states
  what it exposes, to whom, and how a viewer's access is checked.

### Rejected approaches

- **Scripts that watch and edit the DOM Streamlit renders.** They race with
  React's updates, and break silently when markup changes.
- **Overriding browser globals** such as `navigator.language`. That would
  falsify what the frontend reports, for example `st.context.locale`.
- **A new look.** Rewriting or restyling Streamlit's element and widget
  components, beyond what Tier 3 allows.

---

## 6. Documentation and testing

- **D-1.** The README gains an "Extensions" section. It links to this
  policy, lists every extension with its tier and status, and gives the
  portability pattern (A-7).
- **D-2.** The README's "Non-goals" are reworded to match this policy.
  - "Any extensions will be optional and namespaced" becomes a pointer to
    A-1 and A-2.
  - "A new frontend" becomes "a new look": the components stay
    Streamlit's, changed only by Tiers 1–3, while Tier 4 redesigns the
    infrastructure beneath them.
- **D-3.** Each extension has:
  - parity scenarios showing that the unused extension changes nothing (P-2);
  - scenarios for its own behavior;
  - for Tiers 1 and 3, tests against the pinned bundle.

---

## 7. What changes in each specification

| Spec | Changes required |
|---|---|
| 904 uploads on disk | Rename the option to `blitnoi.uploads.spoolThreshold`. Writing large uploads to disk by default is ambient (P-3): list the differences a script could observe, add the parity scenarios, and provide the switch. Close the config-naming question. |
| 8488 asyncio | The session loop is ambient (P-3). Keep it on by default only with the observable differences listed (a current loop where Streamlit raises "There is no current event loop") and a parity scenario for each. Rename the switch to `blitnoi.runner.nativeAsyncio`. |
| 7165 form validation | Parameters under A-1. Put any option under `blitnoi.forms.*`. The frontend work for `aria-invalid` and focus is Tier 3. Close the namespacing question. |
| 5370 `sparsify` | Parameter under A-1. Tier 0 for `st.table` (Styler CSS), Tier 3 for `st.dataframe`. Close the namespacing question. |
| 6336 margins | Parameters on `st.set_page_config` under A-1. Rename the options to `blitnoi.layout.*`. The `config.toml` defaults are Tier 1, and the per-run style element is Tier 0 with Tier 1's selector rules. Close the questions on option placement and delivery. |
| 611 export | `blitnoi export` under A-8. `blitnoi.export.snapshot` becomes `bn.ext.export.snapshot`. Rename the option to `blitnoi.export.inAppSnapshots`. `AppTest.export` falls under A-3. Export artifacts are the Tier 1 exception. |
| 1353 i18n | `st.i18n` becomes `bn.ext.i18n`, and `i18n.*` becomes `blitnoi.i18n.*`. `<html lang>` is Tier 1. Translating the built-in strings is Tier 3, in a later phase. The overlay and the `navigator.language` override are rejected. |
| 875 image annotator | Already follows A-2 and Tier 2: `bn.ext.image_annotator`. Make the tier explicit. |
| 5849 Redis cache | Options become `blitnoi.cache.*`. The only API is for custom backends: `st.App(cache_storage_manager=...)` under A-1, following Streamlit's own proposal (A-4), and the storage interface under `blitnoi.ext.cache_storage` (A-2). Scripts need no change. Close the config-naming question. |
