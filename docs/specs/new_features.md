# New features: evaluation and order

| | |
|---|---|
| Scope | The feature specifications in `docs/specs/`, under the [extensions policy](extensions_policy.md): the first ten, of 2026-09-12; 10827 and 10067, of 2026-09-14; the second round of 2026-09-17, evaluated in §7; 8518, of 2026-09-19, evaluated in §8; 1370, of 2026-09-26, evaluated in §9; the round of small gains of 2026-09-26, evaluated in §10; 9159, of 2026-09-27, evaluated in §11; and the gateway contract, of 2026-10-06, in §13 |
| Status | Reviewed and acted on. What each feature delivered is recorded in §4, what is left of the order in §5, and the second round in §7, as of 2026-09-17. §8, of 2026-09-19: 8518 was delivered whole the same day, and §8.4 records it. §9, of 2026-09-26: 1370 was delivered on 2026-09-27 for Linux and Windows on x86_64, and §9.3 records it; macOS is left. §10, of 2026-09-26: five small features, delivered the same day. §11, of 2026-09-27: 9159 was delivered whole the same day, and §11 records it. §13, of 2026-10-06: the gateway contract, delivered the same day but for preloading, which its measurement turned down |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.68.0 |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |

This document compares the specifications on four questions:
- what each is worth to users;
- how hard it is to build;
- what it changes in Blitnoï's current code;
- in which order to build them.

The estimates are qualitative. They come from the specifications' delivery
sections (§7) and from the size and role of the code they touch. Nothing
has been prototyped or measured.

---

## 1. Scales

**Customer value** combines two things:
- the demand: 👍 and other reactions on the Streamlit issue, as of
  2026-09-12;
- the strategic fit: whether the feature unblocks whole categories of users,
  and whether it strengthens what Blitnoï promises (memory per session,
  scale, drop-in compatibility).

It is rated from 1 (useful to a niche) to 5 (unblocks many users or a whole
market).

**Durability** says how long the feature would set Blitnoï apart. It depends
on Streamlit's stance: a feature Streamlit is about to ship is only an
advantage until Blitnoï's next baseline upgrade, when Blitnoï converges
(policy A-5).

**Difficulty** is the effort, from S (days) to XL (months). It is given twice:
- for the **first useful increment**, meaning the first step of the
  specification's delivery order that users would notice;
- for the **full specification**.

**Impact on current code** covers the modules that change, and the **parity
risk**: the chance of breaking a valid Streamlit script. It is Low when the
work is new code beside the existing code, Medium when it changes a shared
path under an opt-in, and High when it changes the core execution path.

---

## 2. Summary

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [6336](speci_issue_6336.md) | Page margins | 103 | 3 | Long: no maintainer commitment | S | S–M | Low |
| 2 | ✅ | 8563 | Text alternatives, retired: Streamlit's `alt` since 1.65 | 307 | 5 | Short to medium: maintainers want it | S | M–L | Low |
| 3 | ✅ | [5370](speci_issue_5370.md) | Sparsified MultiIndex (`sparsify`) | 138 | 3 | Long: blocked upstream in glide | S–M | M–L | Low |
| 4 | ✅ | [904](speci_issue_904.md) | Uploads on disk (`on_disk`) | 201 | 4 | Short: labelled "likely" | M | M–L | Medium |
| 5 | ✅ | [611](speci_issue_611.md) | Standalone export | 285 | 5 | Long: labelled "unlikely" | M | L–XL | Low |
| 6 | ✅ | [8488](speci_issue_8488.md) | Native asyncio | 153 | 5 | Short: Streamlit's own spec is in review | L | L–XL | High |
| 7 | ✅ | [7165](speci_issue_7165.md) | Form validation | 144 | 4 | Medium: maintainers want it | M | L | Medium |
| 8 | ✅ | [1353](speci_issue_1353.md) | Internationalization | 158 | 4 | Long: "no concrete plan" | M | XL | Low to Medium |
| 9 | ✅ | [5849](speci_issue_5849.md) | Shared cache (Redis, object storage) | 98 | 3 | Medium: `st.App(cache_storage_manager=...)` proposed | L | L | Medium |
| 10 | ✅ | [875](speci_issue_875.md) | Image annotator | 137 | 3 | Medium: the issue was reopened for a native widget | L | XL | Low |
| 11 | ✅ | [10827](speci_issue_10827.md) | Files in object storage (`destination`) | 21, and 189 on #904 | 4 | Medium: opened by a maintainer, who expects "bigger changes to our server framework" first | M | L–XL | Low to Medium |
| 12 | ✅ | [10067](speci_issue_10067.md) | Shared state with reruns (`server_state`) | 17, and 30 on #2838 | 4 | Long: proposed by staff, no maintainer design | M | L | Low |

Value and Durability pull in different directions:
- **611** and **1353** are unlikely to come from Streamlit, so what Blitnoï
  builds there stays an advantage.
- **904**, **8488** and **8563** will probably reach Streamlit. For them,
  Blitnoï's lead lasts until a baseline upgrade. Their value to users now is
  still real.

---

## 3. Shared foundations

Several specifications need the same groundwork. Each piece should be built
once, when the first feature needs it.

| Foundation | Content | Needed by | Difficulty |
|---|---|---|---|
| **B0. Extension base** | The `blitnoi.ext` namespace (policy A-2). Config sections under `blitnoi.*`: the parser already takes three-level names such as `theme.sidebar.*`. The signature allowlist in the parity tests (A-6), and the README "Extensions" section (D-1). | All | S |
| **B1. Page additions (Tier 1)** | A `<style>` element or an `<html lang>` attribute in the `index.html` Blitnoï holds in memory (`crates/blitnoi-server/src/assets.rs`), with the ETag updated. Browser tests that check every selector against the pinned bundle. | 6336, 1353 | S |
| **B2. Patch set (Tier 3)** | Patches applied and checksummed by `scripts/fetch-streamlit-frontend.py`. Blitnoï `.proto` files under `crates/blitnoi-proto/proto/blitnoi/`, with a registry of field numbers in 1000–1999. Their encoding appended to Streamlit's messages. `compat/run_e2e.py` run against the patched bundle. | 8563 (steps 2–4), 5370 (step 2), 7165 (option B), 1353 (last phase) | M, plus a re-port at every Streamlit upgrade |
| **B4. Storage layer (Rust)** | Apache OpenDAL for the object stores and local files, and the `redis` crate, built with rustls on `ring` alone; Python calls release the interpreter lock and wait on the runtime (5849, H8 and H9). | 5849, 10827, 10067 (Redis) | M, plus a task at every OpenDAL minor release |
| **B3. Blitnoï components (Tier 2)** | A JavaScript and CSS build that is reproducible and lives in the repository. Assets shipped in the wheel and registered only when used. | 875 | M, plus maintenance of Blitnoï's first frontend code |

B2 is the most important decision of this list:
- It unlocks the second half of four specifications.
- Each patch adds work to every baseline upgrade.
- It should be built with its first real user (the `alt` of `st.image`, in
  8563), not ahead of it.

*2026-11-24:* B2's patches on the minified bundle are gone since 0.25.0:
the frontend is built from Streamlit's sources, with the source patches of
`frontend/patches/series`
([extensions policy](extensions_policy.md), Tier 3).

Two parity bugs were found while writing the specifications. They come
before any feature, because parity is rule P-1:
- **The script thread is named `Dummy-1`** instead of
  `ScriptRunner.scriptThread`, so some error messages differ from
  Streamlit's (8488, C-7).
- **A failed cache write is reported as "Cannot serialize the return
  value"** (5849).

Both were fixed on 2026-09-13, and the five foundations B0 to B4 are built.

---

## 4. Evaluation of each feature

### 6336: page margins

**Delivered on 2026-09-13.** The `blitnoi.layout.*` options through B1, and
the four `set_page_config` parameters.

- **Value (3).** 103 reactions. The empty band at the top of every page
  annoys nearly everyone who builds a dashboard. The CSS workarounds shared
  in the issue no longer work on 1.63. Blitnoï would promise selectors that
  keep working across its own upgrades.
- **Difficulty (S, then S–M).**
  - One CSS generator.
  - `config.toml` defaults applied through B1.
  - `set_page_config` parameters sent as a style-only `html` delta.
  - Browser tests that measure the result.
- **Impact.**
  - `set_page_config` in `_commands.py`.
  - The config options.
  - `assets.rs`, for the `<style>` injection and the ETag.
- **Risk (Low).** Nothing is sent unless an option or a parameter is set. The
  fragility of the selectors is contained by the tests against the pinned
  bundle.
- **First increment.** The `blitnoi.layout.*` options (Tier 1). They cover
  most requests, with no layout shift.

### 5370: sparsified MultiIndex

**Delivered on 2026-09-14**, both steps: `st.table(sparsify=...)`, then
`st.dataframe`, which leaves the grid lines out inside a sparsified run.

- **Value (3).** 138 reactions, from analysts who read pivot tables and
  crosstabs.
- **Difficulty.**
  - **S–M for `st.table`:** the effect is only CSS, sent in the Styler
    payload the table already applies.
  - **M for `st.dataframe`:** it needs B2, and a patch to how glide draws
    cells, which must stay correct after a sort in the browser.
- **Impact.** `_data.py` and `_dataframe_util.py`. The parameter is added to
  `st.dataframe` only when that step ships.
- **Risk (Low).** Styler CSS is sent only when `sparsify` asks for it.
- **First increment.** `st.table(sparsify=...)`. It is small, and it can be
  built alongside 8563's step 1, which touches the same files.

### 904: uploads on disk

**Delivered on 2026-09-14**, both steps: `on_disk` and `DiskUploadedFile`,
then uploads written to disk as they arrive, with HTTP 507 on a full disk.

- **Value (4).** 201 reactions, and a strong fit with Blitnoï's promise of
  low memory per session.
  - Libraries that only accept a path become usable.
  - Files of several gigabytes stop sitting in memory. Today Blitnoï also
    copies them into Python on every rerun.
- **Difficulty (M, then M–L).**
  - **Step 1:** `on_disk` and `DiskUploadedFile`, with the file written from
    Rust when it is first read.
  - **Step 2:** streaming uploads to disk in the upload endpoint, cleanup of
    the files, and an HTTP 507 error when the disk is full.
- **Impact.**
  - `crates/blitnoi-server/src/uploads.rs`, `session.rs` and `metrics.rs`.
  - `_files.py`, and the uploader in `_widgets.py`.
  - The cache hasher.
- **Risk (Medium).** The upload path is shared by every app. Writing all
  uploads to disk for every session is off by default (P-3), so apps that do
  not use `on_disk` keep today's code path.
- **Durability.** Short: the issue is labelled "likely". If Streamlit ships
  first, Blitnoï adopts its name (A-5).

### 611: standalone export

**Delivered on 2026-09-14:** `blitnoi export` in the `site`, `zip` and `html`
formats, snapshots taken from the app, `AppTest.export()`, and exports
written to a store. The single `html` file, which this document left for
phase 5 after a prototype, ships with the rest.

- **Value (5).** 285 reactions, and Streamlit labels it "unlikely", so this
  is the most durable differentiator of the ten. It serves reports sent by
  email, scheduled generation and archives.
- **Difficulty.**
  - **M for `blitnoi export` and `AppTest.export()`** in the `site` and `zip`
    formats. They build on Streamlit's undocumented static-app mode and on
    `LocalSession`, which already collects the messages of a run.
  - **M for snapshots taken from the app**, which need the session to keep
    its current page's messages.
  - **L–XL, and uncertain, for a single `html` file:** the bundle's modules
    have to be rewired when the file is written. This needs a prototype
    first.
- **Impact.**
  - `cli.py`, which gains a subcommand.
  - A new `blitnoi.ext.export` module.
  - `testing/v1/app_test.py`.
  - `session.rs` and `testing.rs`.
  - The served app does not change.
- **Risk (Low).** New code beside the existing code.
- **Structural risk.** The feature depends on an undocumented frontend mode.
  Every bundle upgrade must check it is still there (Q9).

### 8488: native asyncio

**Delivered on 2026-09-17**, on the Streamlit 1.64 baseline: every step of
§7.3. The thread name landed on 2026-09-13 and async caching came with the
1.64 baseline; the rest followed on 2026-09-17, in option A's shape: a
session loop, scripts compiled so that they `await` at top level, prompt
cancellation woken from Rust, async callbacks, fragments, dialogs and pages
placed where each task reserved its room, async streams, and `AppTest`.
C-5 supersedes the 1.63 current-loop requirements, so the ambient part is
reduced to `blitnoi.runner.currentEventLoop`, off by default, which is what
consumes a plain script's stream on the session loop (D10). See the
[guide](../async-apps.md) and the
technical design.

- **Value (5).** 153 reactions, but it matters most for current apps: LLM
  SDKs, async database drivers, agents.
  - Blitnoï's architecture (one execution thread per run, a Rust server)
    suits it well.
  - Streamlit merged async caching on 2026-09-07 and plans the same design
    (PR #15807). Blitnoï's lead would therefore be short, and following that
    design keeps convergence easy.
- **Difficulty (L, then L–XL).**
  - One event loop per session, and compiling scripts so that they accept
    top-level `await`.
  - Cancelling a pending `await` immediately. This needs the Rust side to
    wake the loop.
  - Awaiting async callbacks, fragments, dialogs and pages.
  - A thread pool shared by all sessions.
  - Async caching, as in 1.64.
- **Impact.**
  - `_runner.py`, `_execution.py`, `_fragment.py`, `_state.py` and
    `_caching.py`.
  - `crates/blitnoi-server/src/session.rs`.
- **Risk (High).** It changes the core execution path, and the stop and
  rerun semantics. The part visible to plain scripts (the current loop) is
  opt-in because of P-3.
- **What the work found.** Placement was the hard half, not the loop: async
  fragments ran one after another until task contexts isolated the container
  stack, the fragment and the page while sharing the run's registries, and
  until containers reserved their position before scheduling.
- **No longer tied to roadmap step 6.** This evaluation asked for the two to
  be planned together, because a session with a loop would have had to stay
  on one sub-interpreter. Sub-interpreters were dropped on 2026-09-17, and
  step 6 is done, so this work stands on its own.

### 7165: form validation

**Delivered on 2026-09-16 (steps 1 and 3 of §7.5).** `required`, `validator`
on widgets and on `st.form`, and `skip_validation` on submit buttons; the
rules run on the server between the submitted values and the callbacks, a
refused submission returns False and keeps what was typed, with an error
after each field and a summary before the first submit button; `AppTest`
widgets report `required` and `validation_error`.

**Completed on 2026-09-18 (steps 2, 4 and 5).** A form with
`clear_on_submit=True` and rules is cleared once a submission is accepted,
by the browser when the server says so: its block goes without the flag,
then again, at the end of the run, with a Blitnoï field on which the patched
form emits its `formCleared`, so that every widget clears as on Streamlit,
uploads included. A required widget's label ends with a red asterisk, which
`blitnoi.forms.showRequiredMarker` turns off. Option B marks the fields in
error and required, links them to their alerts, moves focus to the first in
error, and refuses a blank required `st.text_input` in the browser: 20
patches, one per chunk, re-ported at each baseline upgrade. The
specification's §10 records where the design departs from §7.2.

- **Value (4).** 144 reactions, and a maintainer said "we want to have it".
  It serves business forms and data entry.
- **Difficulty (M, then L).**
  - **Easy:** the rules checked on the server at submission, the refused
    submission, and error alerts built from existing protos.
  - **Hard:** clearing a form with `clear_on_submit` from the server.
    - The browser clears such a form itself. So a form with rules has to
      reach the browser with that flag off, and the server clears it after
      a valid submission.
    - But the form block is sent before Blitnoï knows the form has rules.
    - And a form without rules must still reach the browser byte for byte,
      at the same moment of the run.
    - The specification leaves the design of this point open.
- **Impact.**
  - `_form.py` and `_state.py`, between applying the values and running the
    callbacks.
  - `_widgets.py`: `required` and `validator` on every input widget.
  - `AppTest`.
- **Risk (Medium).** It touches the widget and callback path. The
  byte-for-byte requirement on forms without rules has to be tested closely.

### 1353: internationalization

**Delivered on 2026-09-14**, every phase, the built-in texts included: the
catalogs, the locale of each viewer, CLDR formatting, `<html lang>`, and the
bundle's own texts translated through B2.

- **Value (4).** 158 reactions. It opens Blitnoï to users who don't work in
  English. It is durable, because Streamlit has "no concrete plan".
- **Difficulty.**
  - **M for the first phases:** gettext catalogs, locale resolution,
    `set_locale`, and locale-aware formatting, which needs CLDR data from
    ICU4X or Babel.
  - **L for `<html lang>`** (B1) and the few texts that reach the browser
    through protos.
  - **XL for the built-in texts:** a string table patched into about 15
    chunks of the bundle (B2), and re-ported at every upgrade.
- **Impact.**
  - A new `blitnoi.ext.i18n` module.
  - `_context.py`.
  - `_caching.py`: entries are keyed by locale only when i18n is used.
  - `assets.rs`.
  - A formatting dependency.
- **Risk (Low to Medium).** The cache rule must leave apps without i18n
  unchanged.
- **Watch point.** Until the last phase, "Drag and drop files here" and the
  other built-in texts stay in English. Users will see this as the most
  obvious gap.

### 5849: shared Redis cache

**Delivered on 2026-09-15:** the storage layer split from the cache logic,
custom backends, the Redis backend, and the object storage backend, which
10827 brought OpenDAL in for.

- **Value (3).** 98 reactions. It serves teams that run several replicas of
  an app, which is the audience of Blitnoï's "scale" promise.
- **Difficulty (L).**
  - `_DataCache` first has to be split into cache logic and a storage
    layer. `_caching.py` is 1,894 lines, and `crates/blitnoi-cache` is empty.
  - Then custom backends, with signed entries.
  - Then the Redis backend: generation counters in the store for
    `.clear()`, ages read from the store, and `max_entries`.
- **Impact.**
  - `_caching.py`, the largest and most tested Python module.
  - `blitnoi-cache`, if the Redis client is written in Rust.
  - The config options, the metrics, and `blitnoi cache clear`.
- **Risk (Medium).** The first step is a pure refactoring, so the parity tests
  must stay green throughout. That refactoring is also useful for itself.
- **Watch point.** Sessions and media stay per process, so sticky sessions
  are still needed. Blitnoï must not claim stateless replicas.
- **Decided (2026-09-14).** The `redis` crate for Redis, and Apache OpenDAL
  for an optional object storage backend (5849, §7.2). No request asks for
  a cache in a bucket: that backend waits for a need, or for 10827 to bring
  OpenDAL in.

### 10827: files in object storage

**Delivered on 2026-09-15:** `bn.ext.storage`, stored objects and files on
disk served by ranges, `destination` on `st.file_uploader`, exports to a
store, and presigned downloads.

- **Value (4).** #904's 189 reactions and #9218's crashes show that large
  uploads are a real pain; #10827 was opened by a maintainer. Files that
  outlive the server and that replicas share serve the "scale" promise.
- **Difficulty (M, then L–XL).**
  - The first increment is the storage layer (B4) with `bn.ext.storage` on
    `memory://`, `file://` and `s3://`: new code beside the existing code.
  - Then media entries served by ranges from a store, then `destination`
    on the upload endpoint, with 904's staging, then exports and presigned
    downloads.
- **Impact.** `crates/blitnoi-server/src/media.rs` and `uploads.rs`,
  `python/blitnoi/_files.py` and `_media.py`, a new `blitnoi.ext.storage`,
  about 10 MB more in the extension.
- **Risk (Low to Medium).** Everything is opt-in. The shared paths are the
  upload endpoint and the media route, which change only for sessions that
  use a destination or a stored object.
- **Watch points.** The frontend does not say which widget an upload is
  for, hence staging when a session has several destinations; OpenDAL is
  0.x, and pulls the `rsa` advisory through the Google Cloud Storage and
  Azure signers.

### 10067: shared state with reruns

**Delivered on 2026-09-15:** `bn.ext.server_state` in one process, then
locks and `request_rerun`, then the Redis backend on 5849's client.

- **Value (4).** Reactions are spread over several issues (#10067, #2838,
  #7688, #2180, #7312), and a third-party package with private hacks
  (`streamlit-server-state`, 157 ★) shows the use. Collaborative apps and
  apps fed by outside events are a category Streamlit serves badly.
- **Difficulty (M, then L).**
  - In one process, the server already has what it needs: the broadcast
    channel of "run on save", reruns that keep widget values, and
    fragment-scoped reruns.
  - Across replicas: Redis with publish/subscribe, signed values and
    leases, on 5849's `redis` client.
- **Impact.** `crates/blitnoi-server/src/session.rs` (a second kind of
  change), a new `blitnoi.ext.server_state`, the run context that records
  reads.
- **Risk (Low).** Nothing subscribes until a script reads a shared key.
- **Watch points.** Free-threaded Python makes shared objects really
  shared: the documentation must teach locks and fresh objects. Persisting
  a user's state across visits is left to another specification.

### 875: image annotator

**Delivered on 2026-09-16 (step 1 of §7.3).** `bn.ext.image_annotator` shows
an image with boxes and points drawn over it, in the image's own pixels, as
a components v2 component whose module and styles ship in the wheel and are
served from Blitnoï. The image goes through the media store.

**Completed on 2026-09-18 (steps 2 to 6).** The viewer draws, moves,
reshapes, labels and deletes boxes, polygons, lines and points, with a
pointer or the keyboard alone, zooms, pans and undoes; each completed edit
reruns the app once, forms wait for the submission, and `disabled=True`
shows the shapes read-only. The value is an `ImageAnnotationState`, which
`st.session_state` can set under a new revision; `bn.ext.to_coco`,
`to_yolo`, `from_coco` and `from_yolo` convert it; AppTest finds the widget
and sets its value; a guide, [Annotating images](../image-annotation.md),
walks through a complete app. The standalone package for Streamlit is not
published: the specification leaves it to the project.

- **Value (3).** 137 reactions, from a narrow but committed audience: people
  who build and correct computer-vision datasets.
  - The community component that filled this gap is archived and no longer
    imports.
- **Difficulty (L, then XL).**
  - It is Blitnoï's first frontend code: B3.
  - It is a full editor: boxes, polygons, zoom, undo, keyboard control and
    accessibility.
  - A revision number is needed so that Python can set the widget's value.
- **Impact.**
  - Isolated: a new `blitnoi.ext` module and its assets, on top of
    `components/v2` and the media store.
  - Almost nothing existing changes, but it adds a new kind of maintenance.
- **Risk (Low).**
- **Best as a separate track.** It is also published as a standalone package
  for Streamlit (§7.2 of the specification). It is a good project for a
  contributor with frontend skills, apart from Blitnoï's core.

---

## 5. Recommended order

The order puts first the features that are cheap, valuable and safe, and
builds each foundation with its first user. It then tackles the heavy
changes in order of value, and leaves the isolated or specialized work for
last.

**Where this stands on 2026-09-18.** The whole order is done: phases 0 to
4, 7165 whole since 2026-09-18, and phase 5, which came earlier than
planned: the single `html` file of 611, the built-in texts of 1353, 8563's
step 4, the ambient part of 8488, which the Streamlit 1.64 baseline reduced
to one option, 7165's option B, and 875, whose steps 2 to 6 were delivered
on 2026-09-18. Only 875's standalone package for Streamlit is left, which
its specification leaves to the project.

Of the second round, evaluated in §7, 6687 and 12395 were delivered on the
day they were written, and 5105, 11101 and 6602 on 2026-09-18.

**Phase 0. Groundwork (S).**
1. Fix the two parity bugs: the thread name and the cache error message.
2. Build B0: `blitnoi.ext`, the `blitnoi.*` options, the signature allowlist
   and the README "Extensions" section.

**Phase 1. Quick wins (S each).**
1. 6336 through Tier 1 (B1), then the `set_page_config` parameters.
2. 8563 step 1: the API, Vega-Lite, Mermaid, `AppTest` and the warning.
3. 5370 step 1: `st.table(sparsify=...)`.

**Phase 2. Features closest to Blitnoï's promise (M).**
1. 904 steps 1 and 2: the path, then streaming to disk.
2. 611 `site`, `zip` and `AppTest.export()`, then snapshots taken from the
   app.

**Phase 3. The patch set (M).**
1. B2, built together with 8563 step 2 (`st.image` and `st.pyplot`).
2. 8563 step 3: dataframes and tables.
3. 5370 step 2: `st.dataframe`.

**Phase 4. Heavy changes (L each).**
1. 8488 steps 1 to 6. This said "planned together with roadmap step 6";
   sub-interpreters were dropped on 2026-09-17 and step 6 is done.
   *Delivered whole on 2026-09-17, steps 1 to 8, on the Streamlit 1.64
   baseline.*
2. 7165 steps 1 to 4. *Delivered: steps 1 and 3 on 2026-09-16, 2 and 4 on
   2026-09-18.*
3. 1353 phases 1 to 4.
4. 5849: storage layer, custom backends, then Redis.
5. 10827: the storage layer's object stores (B4) and `bn.ext.storage`,
   stored objects served by ranges, then `destination` on
   `st.file_uploader`, exports to a store and presigned downloads.
6. 10067: shared state in one process, then locks and `request_rerun`,
   then its Redis backend once 5849's client exists.

**Phase 5. Later, or on demand.**
- 875, as a separate track. *Step 1, the widget that shows annotations,
  shipped on 2026-09-16; steps 2 to 6, the editor, on 2026-09-18.*
- The single `html` file of 611, after a prototype. *Delivered on
  2026-09-14, with the rest of 611.*
- The built-in texts of 1353, through B2. *Delivered on 2026-09-14.*
- 7165 option B, the accessibility patches. *Delivered on 2026-09-18.*
- The ambient part of 8488 (`blitnoi.runner.currentEventLoop`). *Delivered on
  2026-09-17, as the one option C-5 leaves of it.*
- 8563 step 4: Plotly, Graphviz and deck.gl. *Delivered on 2026-09-14.*

Reasons for the less obvious choices:

- **6336 before 8563**, despite lower demand. It is the smallest change, and
  it builds B1, so the extension machinery (B0, B1, docs, tests) is proven
  on a trivial case first.
- **611 before 8488**, despite 8488's weight for LLM apps. 611 is long
  lasting, low-risk and medium effort. 8488 is high-risk, and Streamlit is
  close to shipping it. If the project wants Blitnoï to lead on LLM apps,
  8488 can move up to the start of phase 2. It is the one change in this
  order that depends on a product decision rather than on cost. *Both
  shipped, 611 first, as written.*
- **B2 after phase 2.** Its maintenance cost starts the day it exists.
  Building it for 8563's images, the most requested case, gives it a user
  that justifies the cost.
- **5849 late**, although it fits the "scale" promise. Its first step is an
  internal refactoring of the most sensitive module. It is better started
  when a deployment actually needs replicas, or kept until the 1.0
  deployment story (roadmap step 7).

---

## 6. Decisions this order depends on

- **Roadmap priority.**
  - These features compete with roadmap step 7 (1.0, full API coverage).
    Step 6 (parallel execution) is done, sub-interpreters having been
    dropped on 2026-09-17.
  - The order above ranks the features against each other, not against the
    roadmap.
- **Adopting Tier 3 (B2) at all.**
  - Without it, 8563 stays limited to charts, `st.dataframe` gets no
    `sparsify`, and the built-in texts stay in English.
  - With it, every Streamlit upgrade costs a re-port.
- **Open questions in the specifications that block a first increment:**
  - the parameter names `alt_text`, `sparsify` and `margin_*`, to check
    against Streamlit's main branch (A-4);
  - the design for `clear_on_submit` in 7165 (§7.2): decided on
    2026-09-18, the browser clears the form when the server says so
    (§10 of the specification);
  - the formatting engine for 1353 (ICU4X or Babel);
  - the Redis client for 5849 (Python or Rust): decided on 2026-09-14,
    Rust, with the `redis` crate;
  - whether the object stores go into every wheel, given their 10 MB and
    the `rsa` advisory (5849, Q14; 10827, Q8).

---

## 7. Second round: the specifications of 2026-09-17

Five specifications were written on 2026-09-17, after a review of
[Solara](https://solara.dev/), the framework that answered the same needs
with another programming model. Each takes a capability Solara's users value
and expresses it in Streamlit's grammar, under this policy. They are
evaluated on §1's scales, against the demand recorded in Streamlit's own
tracker.

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [12395](speci_issue_12395.md) | Cross-filtering between charts and dataframes | 8, and 283 on #455 | 4 | Medium: opened by a maintainer, no design | S–M | M | Low |
| 2 | ✅ | [6602](speci_issue_6602.md) | Sessions that outlive a disconnection, a reload and a restart | 40, and 21 on #8901, 21 on #10041 | 5 | Long: no maintainer design since 2024 | S | L–XL | Medium |
| 3 | ✅ | [6687](speci_issue_6687.md) | Background tasks that outlive a rerun | 19, and 109 on #8490 | 4 | Short: Streamlit published a design on 2026-03-25 | M | L | Low |
| 4 | ✅ | [5105](speci_issue_5105.md) | Browser storage: local storage and cookies | 65, and 207 on #861 | 4 | Short to medium: two draft specs on `main` | M | L | Low |
| 5 | ✅ | [11101](speci_issue_11101.md) | A grid layout, fixed and rearrangeable | 24, and 71 on #6867, 39 on #5466 | 3 | Medium: "How? TBD", no design | M | XL | Low, but the heaviest patch |

### 7.1 What each is worth

- **12395** is the cheapest feature specified so far: Tier 0, pure Python
  over selections and lazy dataframes that are already shipped, no frontend
  work and no configuration. It turns #455's 283 👍, delivered as raw
  selections, into the dashboards people wanted them for.
- **6602** is the one that fits the promise. Its first increment is a single
  option that replaces a constant (`DISCONNECTED_SESSION_TTL`), and its full
  form makes memory follow connected sessions rather than open tabs, which
  is #6602's own request. It reuses B4 entirely.
- **6687** completes 10067: `bn.ext.request_rerun` is already the hard half.
  Its names are taken from Streamlit's own published design (A-4), so
  convergence is nearly free — and nearly certain, which is what caps its
  durability.
- **5105** has the largest raw demand of the five (65 + 207), and Streamlit
  has draft specifications for both halves, so Blitnoï's lead is short. What
  it can keep is the part those drafts leave out: values before the first
  run, a consistent view within a run, and `HttpOnly` that works.
- **11101** has the demand (24, plus #6867's 71) and the heaviest cost: a
  patch on how a block lays out its children, re-ported at every baseline
  upgrade. Its own §9, Q1 and Q2 ask whether Tier 3 is justified at all.
  *It was not: the delivery needs no patch (11101, §10).*

### 7.2 Recommended order for the second round

It follows §5's rule — cheap, valuable and safe first — and is placed after
what is left of phases 4 and 5.

1. **12395**, whole. It needs nothing built and nothing maintained.
   *Delivered on 2026-09-17: `bn.ext.cross_filter`, the views and their
   self-exclusion, the four selection sources, `cf.widget`, the report,
   push-down into lazy sources, `scope` for fragments and the query
   parameters, with two examples.*
2. **6602 step 1**: `blitnoi.sessions.disconnectedTtl` alone. One option,
   immediate value for #8545 and for laptops that sleep. *Delivered on
   2026-09-18, with steps 2 to 4 (item 5).*
3. **6687 steps 1 and 2**: tasks, states, reruns, then progress and
   cancellation, over 10067's rerun path. *Delivered whole on 2026-09-17,
   the four steps and the two examples, which uncovered
   [blocking finalizers](blocking_finalizers.md), fixed the same day.*
4. **5105 steps 1 and 2**: cookies without `HttpOnly`, then local storage.
   B2 exists; this is its fourth user. *Delivered whole on 2026-09-18, the
   four steps, with `HttpOnly` cookies and the failures, `AppTest` and
   metrics.*
5. **6602 steps 2 to 4**: eviction to a store and resume, over B4.
   *Delivered whole on 2026-09-18, with step 1: eviction to Redis, a bucket
   or a directory, resume in the process, after a restart or on another
   replica, the resume cookie, `bn.ext.sessions`, `AppTest.resume()`, the
   metrics and two examples. The cookie needed no patch: it is set on the
   response to the WebSocket handshake.* *2026-11-24: 0.25.0 removed the
   resume cookie; a reloaded page resumes through the session protocol's
   tab identity.*
6. **11101 step 1 only**: the fixed grid, then measure the re-port cost
   across one Streamlit upgrade before deciding on the rest (11101, Q1).
   *Delivered whole on 2026-09-18, the four steps, with no patch at all: the
   grid is keyed containers placed by styles (its Q2), and a component of
   `st.components.v2` arranges it, so there is no re-port cost to measure.*

### 7.3 A finding this round recorded

**Custom HTTP routes are baseline, not an extension.** #439, "Support custom
HTTP requests", carries 266 👍 and was the largest single demand found in
the tracker. Streamlit answered it: `st.App(routes=..., middleware=...,
lifespan=...)` shipped in 1.53, became the default in 1.57, and is part of
the 1.64 baseline, implemented in `python/blitnoi/_app.py`. No extension is
needed, and none was written.

What the review did find there is a performance question, not a feature one:
an `st.App` that declares any route, middleware or exception handler stops
being served by Blitnoï's server directly and becomes a Starlette application
that proxies every request, WebSocket included, to a loopback port
(`_app.py:200` and `_app.py:281`). The gains recorded in
[performance](../performance.md) for static assets, cold page load and
interactions do not survive that hop. Whether to dispatch an App's routes
from the Rust server belongs with the overload and scheduler work, not here.

---

## 8. Third round: the specification of 2026-09-19

One specification was written on 2026-09-19, from a need of the project's
own rather than from a review: apps that run inside a company, where
accounts are passwords a team manages or entries of an LDAP directory, and
where no OpenID Connect provider will be set up for one dashboard. It is
evaluated on §1's scales.

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [8518](speci_issue_8518.md) | Signing in with managed passwords and a company LDAP directory, with a gate before the script | 206, and 148,000 downloads a month of Streamlit-Authenticator | 5 | Long: Streamlit standardized on OpenID Connect, and calls replacing the reverse proxy a non-goal | M | XL | Low to Medium |

### 8.1 What it is worth

- **Value (5).**
  - #8518 carries 206 👍 and is, in Streamlit's words, "one of the top most
    requested community features". `st.login` answered its OpenID Connect
    half; the other half is served by third-party packages whose downloads
    (148,492 a month for Streamlit-Authenticator, 3,145 for
    streamlit-ldap-authenticator) measure a demand the tracker no longer
    counts, the issue being closed.
  - It unblocks a category, not a use: an app cannot be deployed in most
    companies until someone answers "who can open it?". Today the answer is
    a reverse proxy the app's author has to obtain from someone else.
  - The gate (`blitnoi.auth.required`) is worth as much as the providers. It
    is what a security reviewer asks for first, it also serves apps that use
    `st.login`, and #13002 shows what its absence costs.
- **Durability (long).** The proposal chose OpenID Connect on purpose, lists
  passwords and LDAP as left to "existing plugins", declines to "build
  extremely hardened security into Streamlit", and answered the request for
  custom handlers with "We are not planning to do this right now". The hooks
  it mentions have not appeared in twenty months. If they do, the store and
  the pages remain, and only `bn.ext.auth`'s names converge (8518, C-7).
- **Difficulty (M, then XL).**
  - The first increment, local passwords, is M: a store on Python's
    `sqlite3`, Argon2id from a crate, one page, and a cookie that
    `_auth.py` already signs and reads. Most of it is new code beside the
    existing code.
  - The whole is XL: five steps, a directory client with two modes and two
    directory families to test against (OpenLDAP, and Samba for Active
    Directory), an admin panel, links, three stores, replicas.
  - Its tests cost more than its code: AC-3 (the password appears nowhere),
    AC-4 (failures that cannot be told apart, in bytes or in time) and AC-9
    (two directories in containers) need harnesses the suite does not have.
- **Impact.**
  - New: a crate `blitnoi-auth`, `blitnoi/_auth_local.py`,
    `blitnoi/_auth_pages.py`, `blitnoi/ext/auth.py`, the `blitnoi auth`
    command, and three option tables (`auth`, `users`, `ldap`).
  - Changed: `_auth.user_info_for_connection`, which every connection goes
    through; `_user._get_user_info`; `_auth_routes._auth_logout`; and one
    layer before the router of `crates/blitnoi-server/src/lib.rs`, for the
    gate.
  - A foundation appears, which §3 would call **B5, pages of Blitnoï's own**:
    documents served below `/_blitnoi/`, without any script, under a
    `Content-Security-Policy`, themed from the `theme.*` options and
    translated by 1353's catalogs. A second factor, a consent page or an
    error page would reuse it. The policy does not cover such pages yet
    (8518, C-6).
- **Risk (Low to Medium).** Low while `blitnoi.auth.providers` is empty: the
  endpoints do not exist and the changed functions take today's path, which
  the parity tests hold. Medium because those functions are on every
  connection's path, and because the gate is ambient (P-3).
- **A risk §1's scales do not measure.** Every other extension fails by
  showing something wrong. This one fails by letting someone in, or by
  leaking a password, and a defect found after release is a security
  advisory, not a bug report. It calls for a review by someone who did not
  write it before the first release that includes it, and for the gate to
  be tested as an attacker would: what is served without a cookie, path by
  path.
- **Watch points.**
  - **`st.App` with routes** (§7.3) is a Starlette application in front of
    Blitnoï's server, which it reaches over the loopback interface. A gate in
    the Rust server alone would not cover the App's own routes, which 8518's
    FR-24 includes: the gate has to exist in that front too, and throttling
    by address has to read the forwarded address there, not `127.0.0.1`.
  - **Three crates in every wheel** (`argon2`, `bcrypt`, `ldap3`), used by
    deployments that turn the feature on: the question 5849 and 10827 asked
    of the object stores. They are small, and `ldap3`'s `tls-rustls-ring`
    feature adds no second TLS stack.
  - **Active Directory** is where directory clients fail: nested groups,
    referrals, `userAccountControl`, binds by user principal name. 8518's Q6
    asks to check the Rust client against Samba before committing to it.
  - **The store is state the operator must keep**: a SQLite file beside the
    script is lost by a deployment that rebuilds the app's folder (8518,
    Q9). The cache and the sessions could be lost without harm; accounts
    cannot.
  - **The common-passwords list** has a size, a source and a license to
    choose.

### 8.2 Recommended order

The specification's own order (8518, §7.3) holds, and each step is usable
alone:

1. **Local passwords**: the store, hashing, the sign-in page, the cookie,
   `st.user`, `st.logout()`, `blitnoi auth user`, the audit log. This builds
   B5 with its first user, and already replaces Streamlit-Authenticator for
   a small team.
2. **Sign-ins, throttling and the gate.** Before the directory, not after:
   throttling is what keeps the app from being a way to lock a company's
   accounts (N9), so no directory bind should ship without it.
3. **Roles and management**: `require`, `has_role`, `users`, the admin
   panel, links, the password page, the import.
4. **The directory**: both modes, groups, refresh, `blitnoi auth ldap check`.
   If the first deployment is a company's, step 4 can come before step 3's
   admin panel and links: it needs only step 3's roles, and a directory
   deployment manages no password.
5. **Replicas**: the `"sql"` and `"custom"` stores, the metrics, `AppTest`,
   and the documentation.

Against the roadmap, it competes with step 7 (1.0, full API coverage), as
§6 says of every feature. It is the first extension that decides whether a
deployment can happen at all, rather than how good it is, which argues for
steps 1 and 2 before 1.0 and for the rest as the first deployments ask.

### 8.3 Decisions this depends on

- **A page of the server's, or a form of widgets** (8518, Q1). Everything
  else follows from it: with widgets there is no B5, no gate worth the name,
  and the password is in the script's reach. It must be settled before step
  1.
- **Recording C-6 in the policy**: pages of Blitnoï's own, without script.
  Until then the specification states an exception.
- **The LDAP client, Rust or Python** (8518, Q6), before step 4 only. A
  prototype against Samba settles it.
- **`st.login()` with no argument** leading to Blitnoï's page (8518, Q2):
  the one place where the specification gives a Streamlit name a meaning of
  Blitnoï's.
- **Who reviews it.** The project has no security reviewer of record; this
  feature is the reason to name one.

### 8.4 What was delivered

8518 was delivered whole on 2026-09-19, its five steps together
([Extensions](../extensions/accounts-and-sign-in.md),
[guide](../authentication.md), [directory guide](../directory.md)); its §10
records how the open points were read.

- **§8.3's decisions.** The server's page (Q1). C-6 is in the policy, as
  "Pages of Blitnoï's own". The LDAP client is Rust's (Q6), in a crate
  `blitnoi-auth` with Argon2id and bcrypt, on rustls with `ring`: no C
  toolchain, and nothing LGPL. `st.login()` with no argument leads to
  Blitnoï's page (Q2).
- **The common-passwords list** is Blitnoï's own, with no source to license.
- **Frontend: Tier 0**, as planned: no patch, no protobuf, and `index.html`
  untouched. The sign-in pages carry no script.
- **What is left.** The Rust client was checked against OpenLDAP in a
  container, not against Samba's Active Directory, which Q6 asked for: to do
  before a deployment on Active Directory. No accessibility tool and no
  password manager was run against the pages; the tests check contrasts,
  labels, alerts and focus, and drive the pages in Chromium with JavaScript
  disabled. And the project still has no security reviewer
  of record: this feature is the reason to name one.

---

## 9. Fourth round: the specification of 2026-09-24

One specification was written on 2026-09-24, as the separate specification
611's Q7 asked for: the page as a PDF or an image, built on the snapshot.
It is evaluated on §1's scales.

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [11832](speci_issue_11832.md) | PDF and image export of an app page | 12, and 43 on #5020, 35 on #297 | 4 | Long: #5020 was closed as solved by the "Print" menu item, and "no plan for programmatic PDF export" | S–M | M | Low |

### 9.1 What it is worth

- **Value (4).**
  - Three threads ask for a PDF, 90 reactions in all, and Streamlit's
    answer, the "Print" menu item, is a dialog: no script, no schedule, one
    tab, the dataframe rows on screen.
  - It completes 611 for the personas who file rather than explore: the
    scheduled report sent as an attachment, the audit record.
  - It is not 5: 611 already serves the largest part of the demand, and the
    "Print" item serves the occasional user.
- **Difficulty.**
  - **S–M for the first increment**: `pdf` from the command line with the
    `screen` layout. The prototype of its §2.4 printed a snapshot with
    Playwright in a few lines; the work is the readiness rule and the
    errors.
  - **M for the whole**: the report layout's rewrites of the messages, the
    columns of dataframes, the print stylesheet and its tests, the PNG, and
    a shared browser for running apps.
- **Impact.**
  - `_export.py` (the report layout), a new `_render.py`, `cli.py`,
    `ext/export.py`, `testing/v1/app_test.py`, and three options.
  - A new optional extra, `blitnoi[pdf]`, with Playwright.
  - The served app does not change: Tier 0, and the Tier 1 exception of
    export artifacts for the stylesheet.
- **Risk (Low).** New code beside the export of 611. The structural risk is
  a dependency on a browser for these formats only, and on three test IDs
  of the bundle, which each upgrade checks (its C-4).

### 9.2 Recommended order

Whole, in the order of its §7.3: the renderer and `pdf` with the `screen`
layout, then the report layout and page breaks, then `png`, then renders
from a running app. Its Q1 (paper size), Q2 (default layout) and Q5
(formats of `column_config`) are to settle before step 2; Q3, Q4, Q6 and
Q8 leave the delivery unchanged.

### 9.3 What was delivered

11832 was delivered whole on 2026-09-24
([Extensions](../extensions/static-snapshots.md#pdfs-and-images)); its §10 records how the
open points were read. Two findings reached beyond it: Chromium's sandbox,
which common Linux systems refuse, needed a fourth option
(`blitnoi.export.browserSandbox`); and the page a session keeps for 611 ended
before the status of the finished run, which every snapshot now carries.

Several pages in one PDF, its Q3, followed on 2026-09-24 (its §11): one
snapshot of the pages, printed once, rather than PDFs joined.

---

## 10. Fifth round: the specification of 2026-09-24

[12325](speci_issue_12325.md), the page's tables as an Excel workbook, was
specified and delivered on 2026-09-24, as the next step after 11832's PDF.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [12325](speci_issue_12325.md) | The data of an app page as an Excel workbook | 5, and 74 on #400 | 3 | Medium: a maintainer opened it, for the dataframe toolbar | S | S–M | Low |

- **Value (3).** Few reactions, but it completes the export family for the
  report author: a snapshot to explore, a PDF to file, a workbook to rework,
  which is what BI tools give and what finance and operations teams take in.
- **Difficulty (S–M).** Server-side only, from the snapshot's messages, with
  a pure-Python writer; the columns a dataframe showed come from 11832.
- **Durability.** If Streamlit adds Excel to the dataframe toolbar
  (#12325), it serves one table in the viewer's browser; Blitnoï's workbook
  serves the page and the schedule.

---

## 9. Fourth round: the specification of 2026-09-26 (1370)

One specification was written on 2026-09-26, after a review of what is
left in Streamlit's tracker once the first three rounds are delivered:
Blitnoï holds the ten most upvoted open enhancements, and the next ones are
either announced by Streamlit ("Coming soon" on #5827 and #7749) or pure
frontend work. #1370 stands apart: high demand, labelled
`status:unlikely` by the maintainers, and something Streamlit's own
architecture makes hard while Blitnoï's makes natural. It is evaluated on
§1's scales.

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 🚧 | [1370](speci_issue_1370.md) | The app as a standalone executable: `blitnoi bundle`, a launcher, other platforms, one file, a window | 85, and 10 on #1362, 24 on the renaming comment | 4 | Long: `status:unlikely`, no design in six years, the maintainers point to a forum recipe | M | L, plus the Windows port | None: Tier 0, the frontend is untouched |

### 9.1 What it is worth

- **Value (4).** It unblocks a category: the apps sent to people who have
  no Python. The thread's users are the analyst, the consultant whose data
  must stay on the customer's machine, and the teacher; every one of them
  today either learns PyInstaller's hooks or gives up. It also strengthens
  what Blitnoï already promises: `blitnoi pack` puts the app in the browser,
  `blitnoi bundle` puts it on the desktop, and the same server runs in both.
  It is 4 and not 5 because it serves distribution, not the running app:
  nothing changes for the people who deploy on a server.
- **Durability (long).** Streamlit's server is Tornado in the user's
  Python; making it freeze cleanly is work the maintainers have declined.
  A community package (streamlit-desktop-app) covers PyInstaller on a
  narrow Python range. Nothing in Streamlit's specifications or pull
  requests goes this way.
- **Difficulty (M, then L).** The first increment reuses `blitnoi pack`'s
  assembly (the app's files, a cached runtime download, wheels, a
  manifest) with a native Python from python-build-standalone in the
  place of Pyodide, and adds a small launcher crate. What makes the whole
  L is not the command but the platforms: Blitnoï has never built or run on
  Windows, and the bundle's promise is worth little without it (1370, Q1).
  One file and the window are S and M on top.
- **Impact.** New: `blitnoi/_bundle.py`, `blitnoi/ext/bundle.py`,
  `crates/blitnoi-launch`, `_bundle_assets/` in the wheel, and two options
  (`blitnoi.server.exitWhenIdle` and `blitnoi.cache.persistDir`, from
  [7688](speci_issue_7688.md) and [3018](speci_issue_3018.md)). Changed: the server accepts `server.port = 0` and
  learns to exit when idle; `blitnoi run` prints the URL it listens on.
  Nothing in the frontend or the protobufs.

### 9.2 Recommended order

1. **1370 step 1**: the folder for the build machine's platform, with the
   Linux launcher, the manifest and the licenses. It is useful on its own
   for the Linux teams, and everything after it is assembly.
2. **The Windows port of the server**, as its own item: it gates step 2
   of 1370 and the "prebuilt packages" of roadmap step 7 alike.
3. **1370 steps 2 to 5** as the platforms and the wheels come.

### 9.3 What was delivered

1370 was delivered on 2026-09-27, all five steps of its §7.3, for
`x86_64-unknown-linux-gnu` and `x86_64-pc-windows-msvc`, both built from
Linux ([guide](../bundle.md), its §10):

- `blitnoi bundle`, which builds a folder or a single file (`--onefile`),
  with `--lock`, `--slim`, `--window` and `--icon`;
- `crates/blitnoi-launch`, the launcher: static with musl on Linux, built
  with MinGW-w64 on Windows, with a WebView2 window on Windows;
- `server.port = 0` and `bn.ext.bundle.info()`.

It stays 🚧 for two reasons:

- **macOS is not offered.** Its targets are among the five triples of
  FR-15, but no bundle is built for them yet.
- **The Windows port is not in CI.** The server needed one fix, `file://`
  stores on drive paths, and ran under Wine unchanged. Blitnoï's Windows
  wheel is built in the container of `scripts/docker/`, not in CI. The
  window, which Wine cannot run, is checked on Windows by hand.

These two points are also what is left of the "prebuilt packages" of
roadmap step 7.

---

## 10. Fourth round: the round of small gains of 2026-09-26

Written the same day as §9, from the opposite question: 1370 being a
large undertaking, kept for later, which of the remaining requests are
small and still worth something? Five were chosen, each a day or two,
each Tier 0 or 1 but one, and two of them what 1370 will need
(`blitnoi.server.exitWhenIdle`, `blitnoi.cache.persistDir`).

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | Size | Tier |
|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [3899](speci_issue_3899.md) | `focus=True` on the input widgets | 51 | 3 | Medium: no design, `st.chat_input` alone focuses itself | S | 3, one field and one patch of the element renderer |
| 2 | ✅ | [6867](speci_issue_6867.md) | `blitnoi.layout.density = "compact"` | 71, and 39 on #5466 | 3 | Medium: Streamlit adds one gap option at a time | S–M | 1 |
| 3 | ✅ | [7688](speci_issue_7688.md) | `on_start`, `on_end`, `ending`; `blitnoi.server.exitWhenIdle`; #6611 and #8545 documented as answered | 30, 18, 15 | 3 | Long: no design | S–M | 0 |
| 4 | ✅ | [552](speci_issue_552.md) | `blitnoi.i18n.setHtmlDir`: right-to-left pages | 34 | 3 | Long: open since 2019 | S | 1 |
| 5 | ✅ | [3018](speci_issue_3018.md) | `blitnoi.cache.persistDir` | 22 | 2 | Long: open since 2021 | S | 0 |

### 10.1 What was delivered

All five on 2026-09-26, whole, with their tests and documentation:

- **3899**: the field `blitnoi_focus` (1010) on `Element`, `set_focus` in
  the extension, the parameter on every command FR-1 lists, `.focus` on
  the `AppTest` wrappers, two patches (the decoder, the element
  container), the browser tests of `document.activeElement`.
- **6867**: `_density.py`, eight selectors measured on the 1.64 bundle,
  each checked by a browser test; the bundle marks an explicit `gap=`
  only by a generated class, so compact applies to every block (FR-3's
  fallback), which the documentation says.
- **7688**: the two hooks and `ending` in Python, with the Rust side
  passing `"shutdown"` when the server stops; the idle timer on the
  server's session count; the option; the two statements of FR-8 in the
  docs.
- **552**: the direction from ICU's extended directionality data on the
  request's tag, `dir="rtl"` written after `lang`, the Python `direction`
  aligned on the same data; FR-6 amended, exports having no locale.
- **3018**: the option, resolved once at startup, honored by the disk
  cache, `AppTest` and `blitnoi cache clear`.

### 10.2 What it says

The round cost one day and answered about 280 👍 of requests, against
1370's estimated weeks. The pattern holds from the earlier rounds: the
cheap features are the ones that reuse a foundation already built (the
page style of 6336, the fields and patches of 7165, the session registry
of 6602, the option machinery), and each of them leaves the foundation a
little larger for the next.


---

## 11. Sixth round: the specification of 2026-09-27 (9159)

[9159](speci_issue_9159.md), observability, was specified on 2026-09-27,
to follow 1370. The question was which feature makes Blitnoï's own promise,
scale, visible where it is deployed.

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | First increment | Full | Parity risk |
|---|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [9159](speci_issue_9159.md) | Observability: run metrics, app metrics, OpenTelemetry traces, JSON logs | 18, and 6 on #16730, 4 on #13992 | 4 | Long for runs, waits and traces; medium for cache counters (#14029 proposes `get_stats()`) | M | L | Low: Tier 0, and `/_stcore/metrics` is unchanged by default |

- **Value (4).** The 👍 count is low because the people who ask are the
  ones who deploy, and they vote little on app features. They are the
  people Blitnoï is built for. Without these metrics an operator cannot see
  the sessions and throughput that the benchmarks promise, nor decide when
  to add a replica before overload turns viewers away. Traces answer the
  developer's "why is this page slow", down to the SQL query.
- **Durability.** Streamlit has no scheduler to measure and no design for
  #9159 in two years. Its metrics endpoint grows slowly, with no timing and
  no histograms. Cache statistics may come upstream as a Python API, which
  the specification leaves to them on purpose.
- **Difficulty (M, then L).** The first increment is the run families:
  histograms in `Stat`, a cause and a time on `ScriptRun`, and counting in
  the scheduler and the session. The whole adds the process and traffic
  families, `bn.ext.metrics`, JSON logs, spans in the runner, and a
  dashboard to maintain.
- **Risk (Low).** Everything is new code behind options. The one shared path
  is the recording at the end of a run, which has a cost budget (FR-9)
  measured at the first step.
- **Order.** As the specification's §7.3: the run metrics first, because
  they alone answer the operator; the traces last, because they reuse the
  times the metrics take.
- **Review (2026-09-27).** The five open questions were settled as
  proposed: a bearer token for the endpoint (its FR-25), no OTLP push of
  metrics, fixed buckets, no shim of `stats_mgr`, no labels by viewer. The
  order of its §7.3 is kept, and the work comes after 1370.
- **Delivered (2026-09-27).** Whole, the seven steps of its §7.3; its §10
  records where it departs from the text and what it costs. The run metrics
  cost nothing measurable. A traced run costs about 0.1 ms, most of it in
  OpenTelemetry's Python exporter, which the guide answers with sampling.


---

## 12. Seventh round: the forum review of 2026-10-01

The earlier rounds read Streamlit's issue tracker. This one read its forum,
[discuss.streamlit.io](https://discuss.streamlit.io): about 680 topics, the
most viewed of all time and of the last twelve months in Questions,
Deployment, Components and Community Cloud, set against what Blitnoï already
does. Most of the forum's large requests were answered already:
authentication, cookies, the executable, the app in the browser, dashboards
to rearrange, state shared between sessions, routes for webhooks (`st.App`),
durable sessions, large uploads. Five were not, each asked again and again
and answered with workarounds that fail.

Status: ✅ done, 🚧 in progress or partial, ❌ to do.

| Rank | Status | Issue | Feature | 👍 | Value | Durability | Size | Tier |
|---|---|---|---|---|---|---|---|---|
| 1 | ✅ | [1628](speci_issue_1628.md) | `bn.ext.sessions.expired`, `blitnoi.sessions.expiredNotice`, `AppTest.expire()` | closed upstream, two forum threads in 2025–26 | 3 | Long: upstream closed the issue with reconnection, the silent restart stays | S | 0 |
| 2 | ✅ | [10126](speci_issue_10126.md) | `bn.ext.end()`; `blitnoi.ui.staleOpacity`, `staleDelay`, `runningIndicator` | 24, 28 on #6756, 8 on #9007; four forum threads | 4 | Medium: opened by a maintainer, no design yet | S–M | 0, 1 and 3 |
| 3 | ✅ | [16157](speci_issue_16157.md) | `blitnoi.manifest.*`: the installed app's name, icon and colors | 5, and 35 on #5673 and #7648 | 3 | Long: upstream closed the metadata issues with `set_page_config` | S | 1, amended |
| 4 | ✅ | [7648](speci_issue_7648.md) | `blitnoi.meta.*`: the title, description, preview and robots' instructions crawlers read | 11, and 24 on #5673; the forum's analytics thread, 25k views | 3 | Long: closed upstream with `set_page_config`, which crawlers do not run | S | 1 |
| 5 | ✅ | [7564](speci_issue_7564.md) | `tooltip_field` on every column of `st.column_config` | 58 | 4 | Medium: open, an engineer's API proposal, no work | S–M | 3, two replacements in the grid |

### 12.1 What was delivered

All five on 2026-10-01, whole, with their tests, documentation and two
examples each:

- **1628**: the server tells the runner, before the first run, that the
  session replaces one the browser named and did not get back, by its ID
  or by its resume cookie; a second tab, which keeps nothing from the
  first, is no expiry. The notice is a Streamlit toast. *2026-11-24:* the
  resume cookie is removed since 0.25.0; a reloaded page names its session
  through the session protocol.
- **10126**: `bn.ext.end()` is Tier 0: the run counts the places it takes
  in each container, and `end` sends empty elements to those the last runs
  took after the current one, which the bundle hides. The fading reads two
  custom properties through a one-object patch, `10126-stale-style`, which
  the options' page style sets; the indicator is CSS on `data-testid`
  attributes. Measured in Chromium: the opacity, the indicator, and the
  extra lines gone while the run still waits.
- **16157**: the manifest and the icon are served below `_blitnoi/`, and
  the page gets `<link>` and `<meta>` elements, for which the policy's
  Tier 1 was amended. Chromium parses the manifest without errors and
  reports no installability error.
- **7648** (delivered after the first three, the same day): the options
  give the page its `<title>`, which crawlers read in place of the
  framework's name, and `<meta>` and `<link>` elements; a preview file is
  served below `_blitnoi/`, at an address built from `url`. No script: the
  forum's analytics thread is answered by the server's metrics, as the
  policy keeps scripts out of the page.
- **7564** (the same): the engineer's API, `tooltip_field`, on every
  column function through one decorator, the config unchanged without it;
  the server sends the column's position, counted as the grid counts
  pandas' index columns; a patch of two replacements copies it onto the
  column and gives each cell its `tooltip`, which the grid already shows
  as Markdown. Measured in Chromium on a frame, an Arrow table and an
  editor.
- **The packages of components** (2026-10-02): testing 19 popular ones
  showed that none rendered under `blitnoi run`, as they imported the real
  Streamlit. `import streamlit` now gives Blitnoï in the server process,
  with the internal modules they use mirrored
  ([specification](streamlit_imports.md)): 18 of 19 the same as on
  Streamlit, `compat/run_components.py` checks it.
- **On the way**: an app under `server.baseUrlPath` answered its own page,
  `/base/`, with 404, since axum 0.8 nests a router at `/base` without
  `/base/`; `/base` redirected there. The page is now routed explicitly,
  with a test.

### 12.2 What it says

The forum asks for less than the tracker does, and for different things:
the people who post there deploy apps for others, and their complaints are
about what their viewers see, a form emptied without a word, a page full of
ghosts, an app installed or shared as "Streamlit". Each of the five cost under a day,
because each reused a foundation: the session registry of 6602, the page
style of 6336, the patch machinery of 7165.

## 13. Eighth round: the gateway contract of 2026-10-06

Not a request of the tracker or the forum: what an organization needs to
host many apps behind one sign-in, and what a server of Blitnoï's own, in
front of them, would need of each app
([specification](gateway_contract.md)). Each piece is useful without that
server: to anyone who writes a gateway, a supervisor, or an audit trail.

| Status | Feature | Size | Tier |
|---|---|---|---|
| ✅ | An identity a gateway signs (Ed25519), `st.user` from it, the gate, `st.login`/`st.logout` to the gateway, `st.App` routes | M | 4 |
| ✅ | The control endpoint: `status`, `drain`/`undrain`, `sessions/identity`, `sessions/end`, `check`; the ready file | M | 4 |
| ✅ | The audit log on `blitnoi.audit`, and `bn.ext.audit.record` | S | 0 |
| ❌ | `blitnoi.server.preload`: measured first, 50 to 80 ms of a 0.9 s wake, turned down (D-2) | S | 0 |

### 13.1 What was delivered

On 2026-10-06, whole but for preloading, with Rust and Python tests, the
[guide](../gateway.md), an example gateway in `examples/gateway/` that the
end-to-end test runs, and `bench/bench_wake.py`, the measurement that turned
preloading down. On the way: the comparison of viewers, which keeps a
session, its media and its stored state across a change of roles, learned
the gateway's identities in Rust and in Python alike.
