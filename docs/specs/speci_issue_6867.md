# Functional specification: a compact density

| | |
|---|---|
| Source request | [streamlit/streamlit#6867](https://github.com/streamlit/streamlit/issues/6867), "Compact layout and compact widgets to get the most from the available screen space" |
| Related requests | [#5466](https://github.com/streamlit/streamlit/issues/5466) (customisable layout sizes), [6336](speci_issue_6336.md) (page margins, delivered), [11101](speci_issue_11101.md) (grid layout, delivered) |
| Status | Delivered on 2026-09-26: `blitnoi.layout.density` ([Extensions](../extensions/margins-and-density.md)); FR-3's fallback applies, the bundle marks no explicit gap; part of the round of small gains of 2026-09-26 ([evaluation](new_features.md#10-fourth-round-the-round-of-small-gains-of-2026-09-26)) |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `1408996` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 6336: the page style Blitnoï serves (`_margins.page_style`, `page_style` of the server), its selector rules and its browser tests |

---

## 1. Summary

Streamlit's spacing is made for reading: 1rem between elements, generous
labels, padded expanders and tabs. A dashboard of twelve widgets and four
charts wants the opposite, and #6867 asks for "compact layout and compact
widgets". 6336 gave the margins around the content; this specification
gives the spacing inside it, through one option,
**`blitnoi.layout.density = "compact"`**: a style of the page Blitnoï
serves, which halves the gaps and trims the paddings of Streamlit's own
containers. Tier 1: CSS on `stXxx` class names and `data-testid`
attributes, tested against the pinned bundle.

## 2. Understanding the need

- **#6867**, opened 2023-06-20, 71 👍, `type:enhancement`. The request:
  a compact layout, "smaller gaps between elements, smaller widgets", for
  dashboards and for tools used all day; the comments list the CSS people
  paste into `st.markdown` and how each Streamlit release breaks it.
  Streamlit's answer so far: `theme.baseFontSize` (1.44) and
  `st.container(gap=...)` (1.4x), which set one gap at a time.
- **#5466**, 39 👍, asks for the layout's sizes to be configurable; the
  density is the half of it that is about space, the widths being 6336's
  and the grid's.
- Blitnoï already serves a page style built from options (`_margins`),
  with selectors held to the policy's rule and browser tests that fail
  when a selector matches nothing.

## 3. Goals and non-goals

- **G1.** One option makes the whole app denser: the gaps between elements
  and columns, the widgets' labels, and the paddings of the sidebar, the
  expanders, the tabs, the forms and the chat messages.
- **G2.** Explicit choices keep winning: a container with `gap=` keeps its
  gap, a widget with a `height` keeps it, the margins of 6336 apply on
  top.
- **G3.** Without the option, the page is unchanged, byte for byte.
- **Non-goals.** Smaller fonts (`theme.baseFontSize` does that);
  smaller controls inside a widget (the input's height is BaseWeb's, and
  changing it is Tier 3); a per-run density from `st.set_page_config`,
  which 6336's run style could carry later; a `"spacious"` density.

## 4. Functional requirements

- **FR-1.** `blitnoi.layout.density` (string, `"comfortable"` or
  `"compact"`, default `"comfortable"`), in `[blitnoi.layout]`, by
  `STREAMLIT_BLITNOI_LAYOUT_DENSITY`. Another value stops the server with a
  message listing the two.
- **FR-2.** With `"comfortable"`, no style is added. With `"compact"`, the
  page gets a `<style data-blitnoi-density>` element beside the margins'
  (`<style data-blitnoi-layout>`), with these rules, on selectors made of
  `stXxx` classes and `data-testid` attributes only:
  - the gap of vertical and horizontal blocks: 0.5rem in place of 1rem;
  - a widget label's space below it: halved;
  - the sidebar's inner padding: halved on the sides, and its top padding
    reduced to the header's height plus 0.5rem, unless a `theme.paddingTop`
    reaches the sidebar (Streamlit), which wins by G2
    ([6336 §10](speci_issue_6336.md#10-convergence-with-streamlit));
  - the expanders' and the tabs' content padding: halved;
  - a form's padding: halved;
  - chat messages' padding and gap: halved.
- **FR-3.** A block with an explicit gap (`st.container(gap="medium")`,
  `st.columns(gap=...)`) keeps it: the style's gap rule excludes the
  blocks whose markup declares one, as the bundle marks them; if the
  bundle marks no such thing, the rule applies to all and the documentation
  says so.
- **FR-4.** The rules apply on screen only (`@media screen`), like 6336's:
  printing keeps Streamlit's layout, and 611's exports are unaffected.
- **FR-5.** Every selector is checked against the pinned bundle by a
  browser test that renders each of the containers named in FR-2 and
  asserts the computed style: a selector that matches nothing fails the
  build (policy, Tier 1).
- **FR-6.** The option is not scriptable.

## 5. Compatibility requirements

- **C-1.** Default unchanged; the served page is Streamlit's, byte for
  byte, and `test_margins_served.py`'s rule holds.
- **C-2.** With the margins set too, both styles apply, the margins' last.
- **C-3.** Streamlit ignores the option (K-5).

## 6. Documentation requirements

- **D-1.** The "Page margins" section of `docs/extensions.md` becomes
  "Page margins and density", with the option's row, what compact changes,
  and the dense-dashboard example gaining `density = "compact"`.
- **D-2.** The README's "Page margins" row mentions the density.

## 7. Delivery (non-normative)

- `_config_extensions.py`: the option. `_margins.py`, or a `_density.py`
  beside it: the CSS and its validation; `page_style()` concatenates both
  styles, the density's first.
- `cli.py`: nothing, `page_style()` is already passed to the server.
- `tests/test_density.py`: the CSS, the validation, the served page with
  and without; `tests/test_density_browser.py`: the computed gaps and
  paddings on a page that shows each container, with Playwright, as
  `test_margins_browser.py` does.

## 8. Acceptance criteria

1. With `density = "compact"`, two consecutive `st.write` calls are 8 px
   apart at the default font size, instead of 16.
2. The sidebar's content starts 8 px below the header's height.
3. An expander's body has half the padding it has by default.
4. `st.container(gap="large")` keeps its gap under `compact`, when the
   bundle marks explicit gaps.
5. `density = "cozy"` stops the server with the two accepted values.
6. Without the option, the served page is byte for byte the stock one.
7. Every selector of the style matches at least one element of the test
   page.
