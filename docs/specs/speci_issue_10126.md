# Functional specification: a run under way, without ghosts

| | |
|---|---|
| Source request | [streamlit/streamlit#10126](https://github.com/streamlit/streamlit/issues/10126), "`st.close()` or `st.end()` to close or mark the end of a container and remove stale elements (like a frontend version of `st.stop()`)" |
| Related requests | [#9007](https://github.com/streamlit/streamlit/issues/9007) (ghosts of chat messages), [#6756](https://github.com/streamlit/streamlit/issues/6756) (lock the widgets during a process), [#11371](https://github.com/streamlit/streamlit/issues/11371) (the running man's colors); the forum's "Greying out screen" (2025-10), "Greyed out widgets" (2026-02, twice) and "Customizing 'running man' loading animation" (2025-12) |
| Status | Delivered on 2026-10-01: `bn.ext.end()`, `blitnoi.ui.staleOpacity`, `blitnoi.ui.staleDelay`, `blitnoi.ui.runningIndicator` ([Extensions](../extensions/run-under-way.md)); part of the round of the forum review ([evaluation](new_features.md#12-seventh-round-the-forum-review-of-2026-10-01)) |
| Date | 2026-10-01 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `00fa7d7` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 6336 and 6867: the page style Blitnoï serves, and its selector rules |

---

## 1. Summary

During a rerun, Streamlit keeps what the last run showed until the new run
sends something in its place, and fades it after half a second: stale. That
is right for what will come back. It is wrong for what will not: a step of a
wizard with fewer widgets than the step before, a shorter answer in a chat
message, a branch that shows less. Those elements stay on the page, faded,
until the run ends, which for an app that calls a model or a slow service
is seconds. The forum calls them greyed out, #9007 calls them ghosts, and
the answers are boilerplate: `st.empty()` placeholders, or a
`time.sleep(0.1)` at the end of the script.

This specification gives both halves of the fix:

- **`bn.ext.end()`** marks the end of a container in this run: what the
  previous runs showed after this place goes from the page at once. Tier 0:
  the server sends empty elements to those places, which the bundle hides.
- **`blitnoi.ui.staleOpacity`** and **`blitnoi.ui.staleDelay`** set how
  stale elements fade, from not at all to Streamlit's 0.33 after 0.5 s.
- **`blitnoi.ui.runningIndicator`** replaces the running man of the toolbar
  with a spinner, or hides it.

The options are a page style (Tier 1), and the fading reads two custom
properties through a patch of one object of the bundle (Tier 3).

## 2. Understanding the need

- **#10126**, opened 2025-01-07 by a Streamlit maintainer, 24 👍, open:
  "`st.close()` could discard all following frontend elements within
  whatever container context it's called", especially for "LLM apps that
  include streamed content". It names the two candidate names; the policy's
  A-4 takes one.
- **The forum.** Four threads in twelve months on greyed-out elements, all
  answered with the same FAQ on stale elements and placeholders. The
  "running man" thread rebuilds Streamlit's frontend to change one icon.
- **#6756** (28 👍) asks for widgets locked during a process: a different
  need, whose fading half `staleOpacity` answers in part.
- **The mechanism.** The bundle's stale style is one object,
  `{opacity: theme.opacities.stale, transition: "opacity 1s ease-in 0.5s"}`,
  spread into the element containers', the expanders' and the tabs'
  styles; the element container carries `data-stale`. An element of type
  `empty` has `display: none` on its container. The browser drops what a
  run did not send again when a full run ends successfully.

## 3. Goals and non-goals

- **G1.** One call ends a container: what a longer run left after its
  place goes at once, whatever it was, element or block.
- **G2.** The fading is configurable, including off.
- **G3.** The running indicator is configurable without rebuilding the
  frontend.
- **G4.** Nothing changes for an app that uses none of them: the page and
  the messages are Streamlit's.
- **Non-goals.** Locking widgets during a run (#6756); a custom image for
  the indicator; a per-run setting of the fading, which a run style could
  carry later; changing when the browser drops stale elements.

## 4. Functional requirements

### `bn.ext.end()`

- **FR-1. `bn.ext.end(container=None)`.** Ends the container the next
  command would write to (the innermost `with` block, or the main area), or
  the one given: `st.sidebar`, a container, a column, a tab, an expander, a
  form, a chat message. For each place the session's last runs took in that
  container after the current one, it sends an empty element, which the
  browser shows as nothing. What the script writes there afterwards goes
  after those places.
- **FR-2. What the server knows.** As elements and blocks are sent, the run
  counts the places it takes in each container, by root and block path.
- **FR-3. What the browser may still show.** When a run ends, its counts
  replace the session's if it is a full run that reached its end without an
  error, a stop or a rerun, since the browser then drops what the run did
  not send again; otherwise, a fragment's run among them, they add to the
  session's, place by place, the higher count winning. Too high a count
  costs empty elements; too low a one leaves stale elements, as without the
  extension.
- **FR-4. Limits.** A placeholder (`st.empty()`) holds one element:
  ending it does nothing. The first run of a session has nothing to end.
  Outside a run, `end` does nothing. Anything but a container raises
  `StreamlitAPIException` with `error_id="end-not-a-container"`.

### The fading and the indicator

- **FR-5. The patch `10126-stale-style`.** The bundle's stale style reads
  `opacity: var(--blitnoi-stale-opacity, <the bundle's value>)` and
  `transition: opacity var(--blitnoi-stale-transition, <the bundle's
  value>)`. Without the properties, it is the bundle's style.
- **FR-6. The options**, in `[blitnoi.ui]`, not scriptable:
  - `staleOpacity` (float, 0 to 1, default 0.33): the opacity of stale
    elements; 1 keeps them as they are.
  - `staleDelay` (float, seconds, 0 or more, default 0.5): when the fade
    starts; it lasts a second, as in Streamlit.
  - `runningIndicator` (`"running-man"`, `"spinner"` or `"none"`, default
    `"running-man"`): the toolbar's icon while a script runs. The spinner
    is a ring in the icon's color, slower for a viewer who prefers less
    motion; `"none"` hides the icon, the toolbar's Stop button stays.
  An invalid value stops the server with the accepted values.
- **FR-7. The page.** With the defaults, no style is added. Otherwise a
  `<style data-blitnoi-ui>` element, after the density's and the margins',
  sets the custom properties on `:root` and the indicator's rules, on
  `data-testid` selectors only.

## 5. Compatibility requirements

- **C-1.** With the defaults, the served page is the stock one, byte for
  byte, and the patched style renders as the stock one.
- **C-2.** `bn.ext.end()` sends `empty` elements, which the stock frontend
  renders; scripts that do not call it send the same messages as on
  Streamlit. Counting places costs one dictionary update per element.
- **C-3.** Streamlit ignores the options (K-5), and has no `st.ext`.

## 6. Documentation requirements

- **D-1.** `docs/extensions.md`: a section "A run under way", with
  `end()`, the options, and when to use which; a row in the table.
- **D-2.** The README gains a row.
- **D-3.** Two examples: a chat whose shorter answer clears the longer
  one's paragraphs, and a wizard whose steps do not overlap.

## 7. Delivery (non-normative)

- `_container_end.py`: `note`, called by `_enqueue`, `_block` and the
  wrappers of fragments; `finish_run`, called by the runner; `end`.
- `frontend/patches/10126-stale-style.toml`; `_run_display.py`, whose
  style `cli._page_parts` adds.
- Tests: `test_container_end.py` (AppTest and the messages of a server),
  `test_run_display.py` (the CSS, the served page, the patched bundle),
  `test_run_display_browser.py` (opacities, the indicator and `end()`
  measured in Chromium).
  *2026-11-24:* Blitnoï removed the minified bundle with its `.toml`
  patches and `scripts/fetch-streamlit-frontend.py`; the source patches of
  `frontend/patches/series` carry this change.

## 8. Acceptance criteria

1. A run that shows one line where the last showed four, then waits, has
   one line on the page while it waits with `end()`, and four without.
2. With the defaults, a stale element's opacity is 0.33 after two seconds.
3. With `staleOpacity = 0.6` and `staleDelay = 0`, it is 0.6 after 1.4 s;
   with `staleOpacity = 1`, it stays 1.
4. With `runningIndicator = "spinner"`, the running man is hidden and the
   ring turns; with `"none"`, the icon is hidden.
5. Without options, the served page is the stock one.
6. `bn.ext.end("main")` raises `end-not-a-container`.
