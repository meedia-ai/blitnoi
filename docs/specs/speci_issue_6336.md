# Functional specification: page margins

| | |
|---|---|
| Source request | [streamlit/streamlit#6336](https://github.com/streamlit/streamlit/issues/6336), "Too much blank space wasted at the top of each page -- allow `st.set_page_config( margin_top = 20 )`" |
| Related requests | [#6867](https://github.com/streamlit/streamlit/issues/6867) (compact layout and compact widgets), [#5466](https://github.com/streamlit/streamlit/issues/5466) (customisable layout sizes), [#6057](https://github.com/streamlit/streamlit/issues/6057) (top padding of the sidebar with `?embed=true`, closed) |
| Status | Delivered on 2026-09-13 ([Extensions](../extensions/margins-and-density.md)); the top and bottom margins gave way to Streamlit 1.66's theme paddings on 2026-10-15: [§10](#10-convergence-with-streamlit-166) |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

Every Streamlit page starts its content 6rem (96 px at the default font
size) below the top of the window, and 8rem with top navigation. This does
not change with the layout, the toolbar mode, `ui.hideTopBar` or the theme.
Developers of data-dense apps want that space back. They also want control
over the bottom margin (10rem by default) and the side margins. Today the
only way is to inject CSS that targets Streamlit's internal class names.
Those names have changed across releases, so the workarounds shared in the
issue no longer work on 1.63.

Blitnoï adds four keyword-only parameters to `st.set_page_config`:
`margin_top`, `margin_bottom`, `margin_left` and `margin_right`. It also
adds matching `config.toml` options, in a `[blitnoi.layout]` table, for
app-wide defaults. A value replaces
the space Streamlit computes on that side of the main content area. The
first element is never placed under an opaque header. Blitnoï guarantees the
result across its own frontend upgrades, which is what users ask for when
they say a CSS hack "could break at any time". A script or configuration
that uses none of this renders exactly as on Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

- 103 👍 on the opening post (fplanque, 2023-03-18) as of 2026-09-12. The
  issue is open, labelled `type:enhancement`, `area:layout` and
  `area:styling`. None of the 13 comments is from a maintainer committing
  to it.
- The author's need (2023-03-29): a drill-down "cascade of related tables
  and graphs" where lower elements depend on selections in upper ones. It
  needs more vertical space than the screen gives. Smaller tables are too
  hard to read, and splitting the cascade into pages is impractical. He
  would accept a "tight" layout with every "aesthetic margin" at 10 to 20
  px.
- The most endorsed comment (21 reactions, fplanque, 2023-03-29) rejects the
  CSS workaround: "it could break at any time with a new release. So I'd like
  a clean / officially supported solution".
- The most endorsed workaround (12 reactions, chilleyQSI, 2023-03-21) injects
  CSS on `.appview-container .main .block-container`. It also reports a
  **failure mode**: with too little top padding, the first element is cut
  off.
- "Same issue with sidebar" (7 reactions, fplanque).
- A Streamlit product manager (jrieke, 2023-03-29): "We currently don't have
  any plans to allow this level of customization. But we heard multiple
  requests for a 'tight' layout mode."
- caihua (2025-05-07) spent a long time searching. The working recipe was
  `client.toolbarMode = "minimal"`, `ui.hideTopBar = true`, CSS on
  `.stMainBlockContainer` and `.stVerticalBlock`, and hashed classes such as
  `.st-emotion-cache-t1wise`, whose names change between builds. The deploy
  button still showed.
- "+1" style comments from 2024 to 2026 (chrispy-snps, Avil-Page with 6
  reactions: "one of the most top voted features and is pending from a long
  time", fkerem, dotmobo).
- In #6867 (70 reactions), the issue author cites "whitespace on top of
  screen (see #6336)" as one of several ways Streamlit falls short of
  Excel, Tableau and Shiny for power users. A maintainer answered with
  `theme.baseFontSize` and `row_height` (1.43). Both help, but neither
  touches the page margins.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Dashboard developer** (BI, finance, operations, science) | Show as much as possible above the fold on a laptop screen: a filter row, a table and a chart without scrolling. |
| **Developer of an embedded app** (iframe in a portal, Notion, a company intranet) | Fit the host's frame tightly, with no dead band above or below. |
| **Kiosk and wall-display developer** | Use a fixed screen fully, with no header and no scrolling. |
| **Maintainer of an existing app** | Replace fragile CSS hacks with something that survives upgrades. |

### 2.3 Needs derived from the discussion

- **N1. Control the space above the content.** This is the core request. It
  covers every page of the app, in both layouts.
- **N2. Never hide content.** A small top margin must not put the first
  element under the header (chilleyQSI's cut-off text).
- **N3. Control the space below the content.** The issue lists it as "nice to
  have". chilleyQSI's workaround sets it too. Streamlit leaves 10rem.
- **N4. Control the side margins.** The issue asks for `margin_left` and
  `margin_right`. caihua fights the 5rem wide-mode padding. In wide mode,
  side margins decide how much width the content gets.
- **N5. The sidebar has the same problem** (fplanque's follow-up). It has
  fewer degrees of freedom: its header holds the logo and the collapse
  control.
- **N6. A supported, stable API.** Any mechanism the developer writes today
  must keep working after upgrades (fplanque, 21 reactions).
- **N7. App-wide and per-page.** Most apps want one setting for all pages;
  some want a denser layout on one page. The issue proposes
  `st.set_page_config`, which is per run.
- Interpretations **rejected**:
  - **A general "compact mode"** (#6867) that shrinks widgets, fonts and
    gaps is rejected. It would change how every element renders, it is a
    design project of its own, and `theme.baseFontSize`,
    `st.container(gap=...)` and `row_height` already cover part of it.
  - **`footer_text`**, requested in the same post, is rejected. It is
    unrelated to spacing, and `st.container` at the end of a page, or the
    bottom container, already covers it.
  - **Hiding the header or the deploy button** is rejected here.
    `client.toolbarMode` exists for the toolbar; hiding Streamlit's chrome
    is a separate request. This specification only defines how margins
    interact with the header (FR-6).
  - **Arbitrary CSS injection as the feature** (`st.set_page_config(css=...)`)
    is rejected. `st.html("<style>...</style>")` already does that in
    Streamlit 1.63 and Blitnoï. What users lack is a stable meaning, not a
    way to send CSS.

### 2.4 What Streamlit 1.63 does today

Verified in the frontend bundle Blitnoï serves
(`frontend/build/static/js/index.ByR4Z2EF.js` and `utils.Bid3C9ZE.js`) and
in the installed Streamlit 1.63.0 sources. Sizes are in `rem`, so they scale
with `theme.baseFontSize`. The pixel values below assume the default 16 px.

**Main content area.** It is a `div` with class
`stMainBlockContainer block-container` and
`data-testid="stMainBlockContainer"`, inside the scrolling
`section.stMain`. Its padding:

| Situation | `padding-top` | `padding-bottom` |
|---|---|---|
| Normal (not embedded), any layout, any toolbar mode, with or without sidebar | 6rem (96 px) | 10rem (160 px); 1rem when the bottom container is used (`st.chat_input`) |
| Normal, with `st.navigation(position="top")` and several pages | 8rem (128 px) | as above |
| Embedded (`?embed=true`), with `embed_options=show_padding` or `show_toolbar` | 6rem | 10rem with `show_padding`, else 1rem |
| Embedded, with a sidebar or a non-empty header | 4.5rem (72 px) | 1rem |
| Embedded, nothing else | 2.25rem (36 px) | 1rem |
| Printing | 2.25rem | unchanged |

- **Sides.** 1rem in both layouts. In `layout="wide"`, the sides become 5rem
  when the viewport is at least `736px + 2 × (5rem − 1rem)` wide (864 px).
  The `max-width` is `736px` in `centered` and none in `wide`.
- **Mobile widths.** No media query changes the top or bottom padding.
- **Header** (`header.stAppHeader`, `data-testid="stHeader"`).
  - It is positioned absolutely over the top of the main area, 3.75rem
    (60 px) high. The content scrolls underneath it.
  - It is transparent, with no pointer events and no children, unless it
    has something to show. When it does, it renders
    `div.stAppToolbar[data-testid="stToolbar"]` on an opaque background.
    Anything under the header is then hidden.
  - It has something to show when any of these holds: the logo is shown
    (sidebar closed or absent), the expand-sidebar button is shown (sidebar
    collapsed), top navigation is used, or the toolbar is shown.
- **Toolbar.** It is shown when both of these hold:
  - the app is not embedded, or `embed_options=show_toolbar` is set;
  - `client.toolbarMode` is not `"minimal"`, or there are host menu or
    toolbar items, or the app defines `menu_items`.

  So by default, on localhost or with `"viewer"`, the header is opaque.
  With `"minimal"` and no sidebar, logo or menu items, it is transparent.
- **`ui.hideTopBar`** (a hidden option, sent as `Config.hide_top_bar`) hides
  the status widget, the host toolbar items and the main menu. It does not
  hide the deploy button, and it has **no effect on padding**.
- **Sidebar.**
  - `stSidebarHeader`, which holds the logo or a 2rem spacer and the
    collapse button, is 3.75rem high with a 1rem bottom margin.
  - `stSidebarUserContent` has 1.5rem top padding when page navigation is
    above it, and 6rem bottom padding (`sizes.sidebarTopSpace`).
- **Bottom container** (`stBottomBlockContainer`, used by `st.chat_input`).
  It has 1rem top padding, and 3.5rem bottom padding (2rem when embedded
  without `show_padding`).
- **Gaps.** The default gap between elements in a vertical block is 1rem.
  `st.container(gap=...)` changes it per container.
- **No existing hook.**
  - `PageConfig.proto` has `title`, `favicon`, `layout`,
    `initial_sidebar_state`, `menu_items` and `initial_sidebar_width`.
  - `Config` (in `NewSession.proto`) has `hide_top_bar`, `toolbar_mode`
    and a few flags.
  - `CustomThemeConfig` has colors, fonts, radii and borders. No field of
    any vendored proto mentions padding, spacing or margin.
  - The `theme.*` options of 1.63 have none either.
- **Supported CSS path.** `st.html` with only `<style>` tags is sent to the
  event container and takes no space in the page. This is documented in
  Streamlit's docstring (issue #9388), and Blitnoï does the same
  (`python/blitnoi/_extra_elements.py`).
- **Selector stability.**
  - chilleyQSI's `.appview-container .main .block-container` (2023) no
    longer matches: in 1.63 the main section has class `stMain`, and no
    element has class `main`.
  - caihua's `.stAppViewBlockContainer` (2025) is absent from the 1.63
    bundle; it was renamed to `stMainBlockContainer`.
  - Emotion classes such as `.st-emotion-cache-t1wise` are content hashes
    and change between builds.
  - In 1.63, `stMainBlockContainer`, `block-container`, `stApp`,
    `stAppToolbar` and the `data-testid` values are stable only until
    Streamlit renames them.
- **Blitnoï today.** `set_page_config` has Streamlit's five parameters
  (`python/blitnoi/_page_config.py`). `index.html` is served byte for byte
  from `frontend/build` (`crates/blitnoi-server/src/assets.rs`). Blitnoï sets
  no Content-Security-Policy header.

---

## 3. Goals and non-goals

### Goals

- **G1.** Let developers set the top, bottom, left and right margins of the
  main content area, per app (`config.toml`) and per run
  (`st.set_page_config`).
- **G2.** Never place the first element under an opaque header.
- **G3.** Give a stable meaning to these settings that Blitnoï keeps across
  its frontend upgrades.
- **G4.** Keep every valid Streamlit 1.63 script and configuration rendering
  and behaving exactly as on Streamlit.

### Non-goals

- A compact mode for widgets, fonts or gaps (#6867).
- Hiding or restyling the header, the toolbar or the deploy button.
- A custom maximum content width, or layouts other than `centered` and
  `wide` (#5466). This is a possible follow-up; see §9, Q6.
- Margins inside dialogs, popovers, expanders or other containers.
- Changing the print layout.
- A general CSS-injection API.

---

## 4. Functional requirements

**Since Streamlit 1.66 (2026-10-15).** The top and bottom margins are gone,
options and parameters alike, with no alias: Streamlit's
`theme.paddingTop` and `theme.paddingBottom` set that space (§10). What
follows keeps left and right; the requirements that were about the top and
the bottom alone (FR-4's first two items, FR-6) are kept, marked, as the
record of what was delivered on 2026-09-13.

### 4.1 API surface

**FR-1.** `st.set_page_config` accepts two new **keyword-only**
parameters, after the existing ones (four until 2026-10-15). Each defaults to `None`, which
reproduces Streamlit exactly. This follows A-1 of the extensions policy:
a new capability of an existing command is a keyword-only parameter on
that command, never a new top-level `st` name.

```python
st.set_page_config(
    page_title=None, page_icon=None, layout=None,
    initial_sidebar_state=None, menu_items=None,
    *,
    margin_left: int | float | str | None = None,
    margin_right: int | float | str | None = None,
)
```

```python
import blitnoi as bn

bn.set_page_config(layout="wide", margin_left=20)  # 20 px
bn.set_page_config(margin_left="1rem", margin_right="1rem")  # scale with font size
bn.set_page_config(margin_left=16, margin_right=16)  # use the full width
bn.set_page_config(margin_left="auto")  # back to Streamlit's value
```

**FR-2.** New configuration options in the `blitnoi.layout` section give
app-wide defaults (policy K-1: every Blitnoï-only option lives under
`blitnoi.`, and Blitnoï adds no option to Streamlit's own sections, K-2).
Like every other option, they can be set in `config.toml` as a
`[blitnoi.layout]` table, with environment variables such as
`STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT`, or with flags such as
`--blitnoi.layout.marginLeft`. Both are derived from the option name exactly
as for Streamlit's options (K-3).

```toml
[blitnoi.layout]
marginLeft = 20       # px
marginRight = "auto"  # default
```

| Option | Environment variable | Type | Default |
|---|---|---|---|
| `blitnoi.layout.marginLeft` | `STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT` | number or string | `"auto"` |
| `blitnoi.layout.marginRight` | `STREAMLIT_BLITNOI_LAYOUT_MARGIN_RIGHT` | number or string | `"auto"` |

- The defaults reproduce Streamlit's layout (K-4).
- The options are readable with `st.get_option`.
- They are not scriptable: they shape the `index.html` Blitnoï serves (§7),
  which is fixed at startup. `st.set_option` on them raises Streamlit's
  `config-option-not-scriptable` error, as for any non-scriptable option.
  Per-run values go through `st.set_page_config`.
- None of them is sensitive, so all can be set by a flag.

### 4.2 Values and units

**FR-3.** A margin value is one of the following:

- **`None`** (parameters only): leaves this side as it is in the current run
  (FR-8). Configuration options do not accept `None`.
- **`"auto"`**: Streamlit's own value for this side, computed as in §2.4.
- **A number** (`int` or `float`, not `bool`), finite and `>= 0`: a length
  in CSS pixels.
- **A string `"<number>px"` or `"<number>rem"`**, with a finite,
  non-negative number, such as `"20px"`, `"1.5rem"` or `"0px"`. A bare
  `"0"` is not accepted. Spaces around the value are removed. `rem` is relative to
  the root font size, so it scales with `theme.baseFontSize`, as
  Streamlit's own spacing does.

Other units (`%`, `vh`, `em`) and CSS expressions are not accepted; see §9,
Q7.

**FR-4. Meaning of each side.**

- ~~`margin_top`: the space between the top of the main area and the top of
  the main content. It replaces Streamlit's `padding-top` of the main
  content area in every row of the table in §2.4, except printing.~~
  Removed on 2026-10-15: `theme.paddingTop`.
- ~~`margin_bottom`: the space below the main content, inside the scrolling
  area. It replaces Streamlit's `padding-bottom` of the main content area,
  with or without a bottom container. It does not change the bottom
  container's own padding.~~ Removed on 2026-10-15: `theme.paddingBottom`.
- `margin_left` and `margin_right`: the space between the edges of the
  main area and the content. They apply at every viewport width, and they
  replace both the 1rem padding and the 5rem wide-mode padding.
  - In `layout="wide"`, the content fills the rest of the width.
  - In `layout="centered"`, the content column keeps the maximum width it
    has in Streamlit, and the margins apply around it. They only become
    visible when the viewport is narrower than that column plus the
    margins.
- `"auto"` on a side restores Streamlit's behavior for that side only, with
  all its conditions (embedding, top navigation, wide mode breakpoint).

**FR-5. Scope.** Margins apply to the main content area of the page on
screen, and nowhere else:

- not to the sidebar (see §9, Q5);
- not to dialogs, popovers or toasts;
- not to printing: Streamlit's print styles are unchanged.

### 4.3 Interactions

**FR-6. The header never covers content** (N2). *Removed with the top
margin on 2026-10-15: Streamlit's `theme.paddingTop` is the gap below the
header, whose height it adds when one shows, so content never goes under
it.* Until then: whenever the header is
opaque (§2.4), the effective top margin is the larger of `margin_top` and
the header height (3.75rem). This follows the page's live state: collapsing
the sidebar, showing a logo or opening top navigation raises the effective
margin, and undoing it lowers it again, with no rerun.

- With `client.toolbarMode = "minimal"` and nothing else in the header,
  the header is transparent, and `margin_top` applies as given, down to 0.
- The toolbar, the deploy button, the main menu and the status widget are
  unchanged. They float over the content where Streamlit shows them, in the
  transparent header area.

**FR-7. Embedded mode.** An explicit margin (anything but `"auto"`) applies
in embedded mode too, whatever `embed_options` say. `"auto"` keeps
Streamlit's embedded values, including `show_padding` and `show_toolbar`.
FR-6 still applies when an embedded header is opaque.

**FR-8. Precedence and lifetime.**

1. The `blitnoi.layout.*` options give each side's value at the start of
   every run.
2. `st.set_page_config` calls in the run override them. Calls are additive,
   as for Streamlit's other parameters: `None` leaves a side unchanged,
   and a later call overrides an earlier one for the sides it sets.
3. The values in effect when the run's elements are displayed are those
   after the last call. A call made late in the script moves the content
   when it arrives, so the documentation recommends calling
   `st.set_page_config` first.
4. **Margins do not carry over from one run to the next.** A run that makes
   no call gets the configured defaults. In a multipage app, a page that
   sets margins does not change the pages that do not.
   - With `st.navigation`, calling `st.set_page_config` in the entrypoint
     before `pg.run()` applies the margins to every page.
   - This deliberately differs from `layout`, which the frontend keeps
     until another call changes it. See §9, Q3.
5. A fragment rerun keeps the margins of the last full run.

**FR-9. Layout and other page settings.** Margins are independent of
`layout`, `initial_sidebar_state`, `initial_sidebar_width`, `menu_items`,
`st.logo`, themes and `theme.baseFontSize` (apart from `rem` scaling). A
viewer switching between wide and centered in the settings dialog keeps the
same margins; FR-4 defines them for both layouts.

**FR-10. Scrolling and anchors.** Content that scrolls passes under an
opaque header, as in Streamlit. Links to header anchors (`#section`) keep
Streamlit's behavior.

**FR-11. Widget identity.** Margins do not take part in element or widget
IDs. Setting or changing them never resets widget state, and never shifts
the identity of dialogs, toasts or other event-container elements.

**FR-12. Testing.** `blitnoi.testing.v1.AppTest` exposes the effective
settings of the last run as `at.page_config.margins`, a mapping from
`"left"` and `"right"` (and `"top"` and `"bottom"` until 2026-10-15) to the
normalized value: `"auto"`, or a
string such as `"20px"` or `"1.5rem"`. Nothing related to margins appears
among the app's elements in `AppTest`. `page_config` is a new attribute of
Blitnoï's own testing API, allowed by policy A-3.

### 4.4 Validation and errors

**FR-13.** An invalid parameter value raises `StreamlitValueError`, which
is shown in the app like Streamlit's own API errors, with the message format
of that class and `error_id="page-margin-invalid"`. `StreamlitValueError`
is a subclass of `StreamlitAPIException`, and the `error_id` follows the
existing kebab-case convention, as policy A-9 requires. The message never
suggests the parameter exists on Streamlit:

```
Invalid `margin_left` value. Supported values: a non-negative number of
pixels, a length in px or rem such as '20px' or '1.5rem', 'auto'. Got '-4px'.
```

| Condition | `Got ...` detail |
|---|---|
| Wrong type (not number, string or `None`), or `bool` | `Got <type name>.` |
| Negative, NaN or infinite number | `Got <repr>.` |
| String that is not `"auto"`, `"<number>px"` or `"<number>rem"`, or has a negative number | `Got <repr>.` |

The parameter name in the message is the one that was passed.

**FR-14.** An invalid configuration value stops the server at startup,
before any session, with the same wording as Streamlit's invalid
`client.toolbarMode`:

```
Config 'blitnoi.layout.marginLeft' expects a non-negative number of pixels, a length in px or rem, or 'auto'. Current value: -4
```

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts and configurations are unaffected.**
  - A valid Streamlit 1.63 script cannot pass the new parameters.
  - A valid Streamlit 1.63 configuration cannot set the `blitnoi.layout.*`
    options. Streamlit reports them as "not a valid config option" and
    ignores them (policy K-5).
  - When neither is used, Blitnoï sends the same protobufs and serves the
    same `index.html` bytes as today, and logs nothing new (policy P-2).
  - Every scenario of `tests/test_streamlit_parity.py` and every page of
    `compat/run_e2e.py` gives the same result as before.
- **C-2. Signatures.** The only difference from Streamlit's
  `set_page_config` is the four keyword-only parameters, added last. The
  signature parity check's explicit allowlist lists them as the extension
  parameters of `set_page_config` (policy A-6). Any other difference fails
  the check.
- **C-3. Portability back to Streamlit** (policy A-7 and K-5).
  - A script that passes the parameters raises `TypeError` on Streamlit.
    The documentation shows how to pass them only when running on Blitnoï,
    with the policy's single pattern: test `hasattr(st, "ext")`.
  - A `config.toml` with `[blitnoi.layout]` runs on Streamlit, which reports
    each option as "not a valid config option" and uses default margins.
- **C-4. Stability across Blitnoï upgrades** (N6).
  - For a given set of values, the result of FR-4 and FR-6 is the same in
    every Blitnoï release, whatever Streamlit renames in its frontend.
  - Every frontend upgrade (`scripts/fetch-streamlit-frontend.py`) must
    pass the acceptance tests of §8 before it is accepted.
    *2026-11-24:* the frontend is built from source since 0.25.0
    (`scripts/pin-streamlit.py`, then
    `scripts/build-session-frontend.py`); the rule holds for that build.
  - Tests run every CSS selector of §7 against the pinned bundle. A
    selector that matches nothing fails the build (policy Tier 1), so each
    baseline upgrade surfaces broken selectors.
- **C-5. Convergence with Streamlit** (policy A-5). If Streamlit ships an
  equivalent (a `set_page_config` parameter, a theme option or a "tight"
  layout), Blitnoï adopts its names and semantics.
  - When the semantics are compatible, Blitnoï keeps the parameters and
    options of this specification as aliases for at least one minor
    release, with a deprecation warning.
  - If Streamlit ships `margin_top` (or another name of this
    specification) with different semantics, Streamlit's meaning wins at
    the upgrade (P-1). The release notes describe the change and Blitnoï's
    replacement.

---

## 6. Documentation requirements

- **D-1.** The `set_page_config` docstring documents the four parameters,
  each marked "Blitnoï extension" (policy A-6), with:
  - the accepted values;
  - the header rule (FR-6), and the fact that going below 60 px needs
    `client.toolbarMode = "minimal"`;
  - the per-run lifetime (FR-8), and the `st.navigation` entrypoint
    pattern.
- **D-2.** The configuration reference lists the `blitnoi.layout.*` options,
  with their environment variables and flags, and states that Streamlit
  ignores a `[blitnoi.layout]` table (policy K-5).
- **D-3.** The README's "Extensions" section (policy D-1) lists the
  parameters and options, with their tiers (Tier 1 for the configured
  defaults, Tier 0 for the per-run overrides, §7) and status, and gives
  the portability pattern of C-3.
- **D-4.** A short "dense dashboards" recipe combines margins,
  `client.toolbarMode = "minimal"`, `layout="wide"`,
  `st.container(gap=...)`, `theme.baseFontSize` and `row_height`. It states
  that CSS written against Streamlit's class names is not covered by C-4.

---

## 7. How the margins reach the browser

This section records the constraints that shape delivery, and the frontend
tier each part uses, as policy F-1 requires. The tier assignment is
normative (policy §7, row 6336). The detailed design belongs in a separate
technical design document.

**Hard constraint.** Blitnoï serves Streamlit's frontend unchanged. No proto
field, config field or theme option of Streamlit 1.63 controls any padding
of §2.4 (verified). The paddings are computed inside an Emotion styled
component from props that Blitnoï cannot influence: embedding flags read
from the URL, header state, wide mode.

The only lever is **CSS applied after Emotion's**, which targets
Streamlit's stable class names and `data-testid` values. It follows the
selector rules of policy Tier 1, whichever element carries it:

- Selectors use only `data-testid` attributes and Streamlit's `stXxx`
  class names (`stApp`, `stMain`, `stMainBlockContainer`,
  `stAppToolbar`, ...). They never use the generated `st-emotion-cache-*`
  classes, nor other unprefixed classes such as `block-container`.
- Tests run every selector against the pinned bundle; one that matches
  nothing fails the build (C-4).
- It must win against Emotion's single hashed class. A two-class selector
  such as `.stApp .stMainBlockContainer` does, and so does the same
  selector inside Emotion's wide-mode media query. No `!important` is
  needed.
- It must be scoped to `@media screen`, so that printing stays Streamlit's
  (FR-5).
- FR-6 can be written in CSS alone: `.stApp:has(.stAppToolbar)
  .stMainBlockContainer { padding-top: max(<value>, 3.75rem) }`. The
  toolbar element exists exactly when the header is opaque. `:has()` is
  supported by every evergreen browser since 2023.
- Centered side margins (FR-4) need a matching `max-width` adjustment on the
  same element.
- Any CSP that allows Streamlit already allows inline styles, because
  Emotion injects them.
- The selectors are Streamlit internals. Blitnoï pins its bundle, so each
  upgrade can check them, which C-4 requires.

Options:

- **A. A `<style>` injected into the served `index.html`: policy Tier 1.
  Chosen for the `blitnoi.layout.*` defaults.**
  - When a `blitnoi.layout.*` option is set, Blitnoï adds one `<style>`
    element to the `index.html` it holds in memory (`Assets`). The ETag
    changes accordingly. When no option is set, the served `index.html`
    stays byte-identical to the pinned bundle's (P-2).
  - It never adds a `<script>` element (policy Tier 1).
  - It applies from the first paint, with no layout shift, and changes no
    bundle file.
  - It is app-wide only: it cannot follow `set_page_config` or differ by
    page.
  - Why Tier 1: Tier 0 data arrives only with the first run, so it cannot
    place the first element correctly in the first frame (AC-13).
- **B. A style element in the event container, sent with the run: policy
  Tier 0, with Tier 1's selector rules. Chosen for the `set_page_config`
  overrides.**
  - When a run's effective margins differ from `"auto"`, Blitnoï emits one
    style-only `html` delta into the event container. This is the
    mechanism Streamlit documents for `st.html("<style>...")`: an existing
    proto field and a content format the stock frontend already renders,
    so it is Tier 0.
  - It follows `set_page_config` and naturally ends with the run (FR-8).
  - It arrives after the first delta, so the page shifts once on load and
    on page change.
  - It must be hidden from `AppTest`'s element tree (FR-12), and it must
    not shift event-container identities (FR-11).
  - It needs a check that stale-element clearing and fragment reruns keep
    or drop it as FR-8 says.
  - Why Tier 0: it is the lowest tier that follows `set_page_config` per
    run. Its CSS targets Streamlit internals, so it obeys the same selector
    rules and bundle tests as Tier 1.
- **C. A proto extension and a pinned bundle patch: policy Tier 3. Not
  used.**
  - A Blitnoï-only field would carry the values, declared in a separate
    Blitnoï `.proto` under `crates/blitnoi-proto/proto/blitnoi/`, mirroring
    `PageConfig`, with a field number in the 1000–1999 registry. The stock
    frontend ignores unknown fields.
  - A patch to the `index` chunk feeds them to the styled component.
  - This is exact and shift-free, with no selector dependency. But it
    changes the chunk's content hash, and must be re-ported on every
    Streamlit upgrade.
  - Why not: Tier 3 is for behavior that no Tier 0 hook reaches, and B
    reaches the main content area's padding (policy F-1: lowest tier that
    meets the need). The one-time shift of B on load and on page change
    is accepted, since A covers the common case without shift.
- **D. Upstream contribution.** Propose the feature to Streamlit, whose
  maintainers have heard the "tight layout" request. This is desirable, but
  not under Blitnoï's control, and no maintainer has committed to it.

A and B produce the same CSS from one function. They coexist: A for the
configured defaults (no shift in the common case), B for per-run overrides.

**Rejected** (policy §5): a `<script>` that watches the rendered DOM and
rewrites the padding. It races with React's updates and breaks silently
when markup changes.

**Suggested delivery order**

1. One CSS generator for FR-4 and FR-6. Acceptance tests that load the
   pinned bundle in a browser and measure the result (§8). These tests
   also guard the selectors (C-4).
2. `blitnoi.layout.*` options through option A (Tier 1). This covers the
   app-wide need of most requesters, with no shift.
3. `set_page_config` parameters through option B (Tier 0), with `AppTest`
   support.
4. The sidebar (§9, Q5), once its semantics are decided.

---

## 8. Acceptance criteria

All measurements are in a real browser, on the pinned bundle, at a
1280 × 800 viewport and the default font size unless stated.

- **AC-1. Parity.**
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before.
  - With no `blitnoi.layout.*` option and no margin parameter, the served
    `index.html` is byte-identical to `frontend/build/index.html`, the
    protobufs are identical to Streamlit's, and no new log line appears.
    Parity scenarios in `tests/test_streamlit_parity.py` cover this
    (policy D-3).
- **AC-2. Defaults unchanged.** Pages rendered with all margins `"auto"` are
  pixel-identical to Streamlit 1.63 in these cases: centered and wide;
  toolbar `"auto"` and `"minimal"`; with and without sidebar; top
  navigation; embedded with and without `show_padding`.
- **AC-3. Top margin, transparent header.** With `client.toolbarMode =
  "minimal"`, no sidebar, logo or menu items, and `margin_top=20`, the first
  element's top is 20 px below the top of `stMain`.
- **AC-4. Top margin, opaque header.**
  - With the toolbar shown and `margin_top=20`, the first element's top is
    60 px below the top of `stMain`, and the element is fully visible.
  - Collapsing a sidebar in a minimal-toolbar app switches the offset
    between 20 px and 60 px, with no rerun.
- **AC-5. Units.** With `theme.baseFontSize = 12`, `margin_top="2rem"` gives
  24 px, and `margin_top=24` gives 24 px.
- **AC-6. Bottom and sides.**
  - `margin_bottom=0` leaves no space below the last element when scrolled
    to the end.
  - With `st.chat_input`, the bottom container's padding is unchanged.
  - In wide layout, `margin_left=16, margin_right=16` gives 16 px side
    margins at both 1280 px and 600 px viewports.
  - In centered layout at 1280 px, the content column has the same width
    as without margins.
- **AC-7. Lifetime.**
  - In a two-page app where page A sets `margin_top=0` and page B does not,
    B shows the default offset after navigating from A.
  - With the call in the `st.navigation` entrypoint, both pages show it.
  - A fragment rerun does not change the margins.
- **AC-8. Precedence.** With `blitnoi.layout.marginTop = 10` and a run calling
  `st.set_page_config(margin_top=30)` then `st.set_page_config(page_title="x")`,
  the effective top margin is 30 px, and `at.page_config.margins["top"]` is
  `"30px"`.
- **AC-9. Validation.** `margin_top=-1`, `margin_top="5%"`, `margin_top=True`
  and `margin_top=float("nan")` each raise the error of FR-13, with that
  exact message and `error_id`, and each is a `StreamlitAPIException`.
  `blitnoi.layout.marginTop = "big"` stops startup with the message of
  FR-14.
- **AC-10. Embedded.** With `?embed=true&embed_options=show_padding` and
  `margin_top=8`, the first element is 8 px from the top.
- **AC-11. Print.** The print preview of a page with `margin_top=0` is
  identical to the one without margins.
- **AC-12. No side effects.**
  - Widget values, `st.data_editor` edits and dialog state survive a rerun
    that changes the margins.
  - The `AppTest` element tree is the same with and without margins.
- **AC-13. Load shift.** With margins set only in `config.toml`, the first
  element is at its final offset in the first rendered frame.
- **AC-14. Configuration sources.**
  - `STREAMLIT_BLITNOI_LAYOUT_MARGIN_TOP=20` and
    `--blitnoi.layout.marginTop=20` each give the same result as
    `marginTop = 20` in a `[blitnoi.layout]` table.
  - `st.get_option("blitnoi.layout.marginTop")` returns the configured
    value. `st.set_option("blitnoi.layout.marginTop", 0)` raises Streamlit's
    `config-option-not-scriptable` error.
  - Streamlit 1.63, given the same `config.toml`, reports the options as
    "not a valid config option" and renders default margins.
- **AC-15. Served page and selectors** (policy Tier 1, D-3).
  - With a `blitnoi.layout.*` option set, the served `index.html` differs
    from `frontend/build/index.html` only by one added `<style>` element.
    It contains no added `<script>` element.
  - No selector of §7 contains `st-emotion-cache-`, and each uses only
    `data-testid` attributes and `stXxx` class names.
  - Every selector of §7 matches at least one element of the pinned bundle
    in the scenarios of AC-2 to AC-6 that it targets. The test fails the
    build otherwise.
- **AC-16. Signature.** The signature parity check passes with the four
  parameters on its allowlist for `set_page_config`, and fails if any
  other difference is introduced. The docstring marks each of them
  "Blitnoï extension".

---

## 9. Open questions

- **Q1. Names.** Resolved by the extensions policy (§3, A-1 and A-4):
  `margin_top`, `margin_bottom`, `margin_left` and `margin_right`, as
  keyword-only parameters of `st.set_page_config`. Before implementation,
  the A-4 check of Streamlit's main branch, open specifications and pull
  requests must confirm that no maintainer has proposed another name for
  the same feature.
  - The recommendation was `margin_top` / `margin_bottom` /
    `margin_left` / `margin_right`, the issue's own words.
  - Alternatives are `padding_*`, which is technically what changes, or a
    single `margins=(top, right, bottom, left)`.
  - "Margin" is how users think of the space around the page. A CSS-style
    tuple is compact but error-prone.
- **Q2. Header rule.** Clamp to the header height (FR-6), or let content go
  under the header?
  - The recommendation is to clamp. Hidden content is the one failure
    reported in the thread, and `client.toolbarMode = "minimal"` gives
    full control to those who want it.
- **Q3. Lifetime.** Per run (FR-8), or sticky like `layout`?
  - The recommendation is per run. It is deterministic, it does not depend
    on navigation history, and the entrypoint pattern covers app-wide
    needs.
  - The cost is an inconsistency with `layout`, which the documentation
    states.
- **Q4. Where the options live.** Resolved by the extensions policy (§4,
  K-1 and K-2): `blitnoi.layout.*`, written as a `[blitnoi.layout]` table.
  Blitnoï adds no option to Streamlit's sections, and the README's
  namespacing non-goal is reworded by policy D-2.
  - The question was: `[layout]`, `theme.*` or a `[blitnoi]` section?
  - `theme.*` would suggest per-theme values (`theme.light`,
    `theme.dark`), which makes no sense for margins.
  - The README's non-goals ask for namespaced extensions. A `[blitnoi]`
    section is the safest against a future Streamlit `[layout]`, at the cost
    of discoverability. C-5 covers a collision either way.
  - The earlier proposal to allow un-namespaced extensions that satisfy
    C-1 is withdrawn: policy K-2 forbids adding options to Streamlit's
    sections, and a future Streamlit `[layout]` cannot collide with
    `[blitnoi.layout]`.
- **Q5. Sidebar** (N5). The sidebar header holds the logo and the collapse
  control, so its 3.75rem cannot simply be removed.
  - The recommendation is a follow-up: `sidebar_margin_top` controls the
    space between the sidebar header and the first item (1rem today).
  - The follow-up should also study letting the header shrink when there is
    no logo.
- **Q6. Content width** (#5466). Should a `content_max_width` complete
  this, to widen the centered column or cap the wide one? The
  recommendation is a separate specification, because it touches how
  `layout` is defined.
- **Q7. More units.** `vh`, `%` or `calc()`? The recommendation is no for
  now. `px` and `rem` cover every request in the thread, and the others make
  validation and FR-6 harder to define.
- **Q8. `embed_options=show_padding`.** Should the host's request for
  standard padding win over the developer's explicit margins? The
  recommendation is no (FR-7): the developer knows the app's layout, and
  `"auto"` keeps the host's control.
- **Q9. Delivery.** Resolved by the extensions policy (§5 and §7, row
  6336): option A (Tier 1) for the configured defaults, option B (Tier 0,
  with Tier 1's selector rules) for the per-run overrides, D pursued in
  parallel. C (Tier 3) is not used, because a Tier 0 hook reaches the
  padding; adopting it later would need an amendment showing that B does
  not meet the need.
  - The question was: which of options A to D of §7? The recommendation
    was A, then B, with D pursued in parallel, and C only if measured
    layout shift under B proved unacceptable.

---

## 10. Convergence with Streamlit 1.66

Done on 2026-10-15, at the upgrade to Streamlit 1.66.0 (released on
2026-10-14), as prepared below; [what was done](#what-was-done-2026-10-15)
closes the section. Prepared on 2026-10-12, before the release that brings it. Streamlit's
specification `specs/2026-09-17-page-content-padding` (merged on
2026-10-02, #17032) answers #6336, and PR
[#17350](https://github.com/streamlit/streamlit/pull/17350) implements it
(open; read at `465b7eb`, 2026-10-10). This section says what Blitnoï does
when it lands; it is to be checked against the release, as the dry runs of
1.64 and 1.65 were.

**What Streamlit brings.** Theme options, not page parameters:
`theme.paddingTop` and `theme.paddingBottom`, in `[theme]`, overridden for
the sidebar by `[theme.sidebar]`, and allowed in the light and dark
sections. `NewSession`'s `CustomThemeConfig` carries them as
`padding_top` = 67 and `padding_bottom` = 68. Its specification rejects
`st.set_page_config(margin_top=...)` as the only API, keeps it open as a
later per-page override that would take precedence over the theme, rejects
a density preset, and leaves left and right to a "fast follow".

| | Streamlit (#17350) | Blitnoï |
|---|---|---|
| Where | `theme.paddingTop`, `theme.paddingBottom`, `[theme.sidebar]` | `blitnoi.layout.margin*` options and `margin_*` on `st.set_page_config`, per run |
| Sides | top, bottom | top, bottom, left, right |
| Top | the gap **below** the header: the header's height is added whenever a header is shown | the space from the top of the main area; an opaque header raises it to the header's height (FR-6), a transparent one does not |
| Bottom | replaces the inset, with or without `st.bottom` | the same (FR-4) |
| Values | quoted `rem` or `px`; a bare numeric string is pixels (`"0"` allowed); an unquoted TOML number is ignored with a warning | a number of pixels, or `"<n>px"`, `"<n>rem"`, `"auto"`; a bare `"0"` is refused |
| Invalid value | a warning, and the default | the server stops (FR-14), or `page-margin-invalid` (FR-13) |
| Sidebar | yes, by `[theme.sidebar]` | no (FR-5) |
| Printing | the configured top, without the header | unchanged (FR-5) |
| Embedding | a configured value wins over `show_padding` and `show_toolbar` | the same (FR-7) |

**What Blitnoï does.** The rule is the one of policy A-5: what Streamlit
does is Streamlit's, as it does it, and Blitnoï keeps only what Streamlit
does not do and is worth having.

- **Top and bottom go, options and parameters alike.** `theme.paddingTop`
  and `theme.paddingBottom` answer the need; a second way to set the same
  spacing, with another meaning of "top", would only make the page harder
  to reason about. At the upgrade, `blitnoi.layout.marginTop`,
  `blitnoi.layout.marginBottom`, and the `margin_top` and `margin_bottom`
  parameters of `st.set_page_config` are removed, with no alias. The
  release notes give the replacement: under an opaque header, a top margin
  of M becomes `paddingTop` = M less the header's 3.75rem, or `"0"` when M
  is smaller. A per-page value is not kept for its own sake: Streamlit's
  specification leaves one for later, if asked for, and Blitnoï takes it
  when it comes.
- **Left and right stay Blitnoï's** (`margin_left`, `margin_right`,
  `blitnoi.layout.marginLeft`, `marginRight`): Streamlit has nothing for
  them yet, and wide dashboards ask for the space. When Streamlit's
  announced follow-up lands, they go the same way.
- **The sidebar is Streamlit's.** Blitnoï adds nothing to `[theme.sidebar]`.
- **Density stays Blitnoï's.** Streamlit's specification rejects a density
  preset (its Option 4), so `blitnoi.layout.density` is not redundant. An
  explicit theme padding wins over it, by [6867](speci_issue_6867.md)'s
  G2: the compact rule for the sidebar's top padding (its FR-2) must not
  apply when `theme.sidebar.paddingTop` is set.
- **AppTest.** `at.page_config.margins` keeps `"left"` and `"right"` alone.

**The work, at that baseline upgrade.**

1. Port the two theme options and their checks (`config.py`, and the
   session's theme message, which skips an unquoted number with
   Streamlit's warning).
2. Remove the top and bottom options and parameters, their styles, their
   checks, their tests, and their entries in the signature allowlist.
3. Exclude the sidebar's top padding from the compact density when the
   theme sets it.
4. Parity scenarios: the same `[theme]` padding on Streamlit and on
   Blitnoï gives the same `NewSession` and the same offsets in a browser,
   with and without a header, top navigation and `st.bottom`.
5. Update §4, `docs/extensions.md` (Page margins), the examples, and the
   release notes.

### What was done (2026-10-15)

**Checked against the release.** 1.66.0 ships #17350 as read at `465b7eb`,
with #17449 (the bottom fallbacks written with `??`, same behavior): the
options, their sections, `padding_top` = 67 and `padding_bottom` = 68, the
values, the warnings and the header's height added below it all hold. One
point the table above did not say: the sidebar **inherits** `[theme]`'s
paddings when `[theme.sidebar]` does not set them, in the frontend. Its top
padding is the sidebar header's bottom margin without page navigation, and
the user content's top padding with it.

1. **Ported.** The twelve options came with the generated configuration
   (`theme`, `theme.sidebar`, the light and dark sections and their
   sidebars). `CustomThemeConfig` takes them as Streamlit's
   `_populate_theme_msg` does, an unquoted number left out with its
   warning (`_config._theme_message`); the frontend checks the strings.
2. **Removed, with no alias:** `blitnoi.layout.marginTop` and
   `marginBottom`, `margin_top` and `margin_bottom` on
   `st.set_page_config`, their CSS (the `max(top, 3.75rem)` rule of FR-6
   with them), the signature allowlist's entries, and `"top"` and
   `"bottom"` in `at.page_config.margins`. Passing them now raises
   `TypeError`, and the options are unknown.
3. **Density.** The compact rule for the gap below the sidebar's header
   (6867, FR-2) is left out when a `paddingTop` reaches the sidebar: its own
   or `[theme]`'s, which it inherits, in any section, as a value the
   frontend takes. That is wider than step 3 said (`theme.sidebar` alone),
   because of the inheritance.
4. **Parity.** `tests/test_streamlit_parity.py` compares the `NewSession`
   of both servers for paddings in every section, an unquoted number and a
   value the frontend refuses; `tests/test_theme_padding_browser.py`
   measures both in a browser with a header, without one, with top
   navigation, with `st.bottom`, with sidebar overrides, and unset: the same
   offsets in all six.
5. **Documents.** §4, `docs/extensions.md`, the three examples that used top
   and bottom margins (`margins_dashboard.py`, `margins_presets.py`,
   `density_dashboard.py`, now on side margins and theme paddings), and
   the upgrade notes of Streamlit 1.66.

---

## Appendix A. Evidence

- Issue #6336:
  - opening post (fplanque, 2023-03-18, 103 👍);
  - comments by fplanque (2023-03-18, 7 reactions; 2023-03-29, 21
    reactions), chilleyQSI (2023-03-21, 12 reactions, CSS workaround and
    cut-off screenshot), carolinefrasca (2023-03-20), jrieke (2023-03-29),
    chrispy-snps (2024-07-04), drmaddy736 (2025-03-13), caihua (2025-05-07,
    two comments), Avil-Page (2025-07-18), fkerem (2025-07-31) and dotmobo
    (2026-05-02).
- Issue #6867: opening post (dcbb, 2023-06-20, 70 reactions); comments by
  lukasmasuch (2025-02-12: `theme.baseFontSize`, `row_height`) and OSuwaidi
  (2023-09-07: side whitespace next to the sidebar).
- Issue #5466: opening post (CharlyWargnier, 2022-10-03, 39 reactions).
- Streamlit 1.63.0 frontend bundle, `frontend/build/static/js/`:
  - `index.ByR4Z2EF.js`, styled component `e15ve43o4`
    (`stMainBlockContainer`): the top padding cascade of 2.25rem, 4.5rem,
    6rem and 8rem; `padding-bottom` of 10rem or `spacing.lg`; the wide-mode
    media query. Styled component `e15ve43o7` (`stBottomBlockContainer`).
  - `index.ByR4Z2EF.js`, the App render: `showPadding = !isEmbed() ||
    show_padding`, `shouldShowToolbar`, and `hideTopBar` gating the
    status widget, toolbar items and main menu.
  - `index.ByR4Z2EF.js`, the header (`stHeader`, `e1yxiy6j1`): absolute,
    `sizes.headerHeight`, transparent with no children when empty. The
    sidebar header (`eelgd2m4`) and user content (`eelgd2m1`).
  - `utils.Bid3C9ZE.js`: `sizes` (`headerHeight: 3.75rem`,
    `contentMaxWidth: 736px`, `wideSidePadding: 5rem`,
    `sidebarTopSpace: 6rem`, `appDefaultBottomPadding: 3.5rem`) and the
    `embed_options` values (`show_toolbar`, `show_padding`,
    `disable_scrolling`).
- Streamlit 1.63.0 Python sources: `commands/page_config.py` (signature),
  `config.py` (`client.toolbarMode`, hidden `ui.hideTopBar`, the list of
  `theme.*` options, the warning for unknown options), `elements/html.py`
  (style-only HTML to the event container), `errors.py`
  (`StreamlitValueError`).
- Vendored protobufs: `PageConfig.proto`, and `NewSession.proto` (`Config`,
  `CustomThemeConfig`).
- Blitnoï: `python/blitnoi/_page_config.py`, `python/blitnoi/_config.py`
  (`client_config`), `python/blitnoi/_extra_elements.py` (`st.html`), and
  `crates/blitnoi-server/src/assets.rs` (`index.html` served as is).

## Appendix B. Glossary

- **Main area:** the scrolling `section.stMain` that holds the page content,
  to the right of the sidebar.
- **Main content area:** `stMainBlockContainer`, the block inside the main
  area whose padding this specification controls.
- **Opaque header:** the 3.75rem header when it shows a logo, the
  expand-sidebar button, top navigation or the toolbar. It has a solid
  background and hides what scrolls under it.
- **Event container:** Streamlit's container for elements that take no place
  in the page (toasts, dialogs, style-only HTML).
