# Functional specification: pages written from right to left

| | |
|---|---|
| Source request | [streamlit/streamlit#552](https://github.com/streamlit/streamlit/issues/552), "Streamlit should support RTL languages" |
| Related requests | [1353](speci_issue_1353.md) (internationalization, whose N5 this completes: its FR-17 gives `bn.ext.i18n.direction` and leaves the page's direction to the script) |
| Status | Delivered on 2026-09-26: `blitnoi.i18n.setHtmlDir` ([Extensions](../extensions/i18n.md)); FR-6 amended, exports have no locale; part of the round of small gains of 2026-09-26 ([evaluation](new_features.md#10-fourth-round-the-round-of-small-gains-of-2026-09-26)) |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `1408996` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 1353's FR-18: `blitnoi.i18n.setHtmlLang`, the page served with the request's `lang` |

---

## 1. Summary

Arabic, Hebrew, Persian and Urdu are written from right to left, and a page
that does not say so shows them wrong: punctuation on the wrong side, mixed
numbers broken, the sidebar and labels on the side the eye does not start
from. Streamlit's page declares `lang="en"` and no direction. 1353 lets
Blitnoï declare the request's language on `<html>`; this specification adds
the direction with it, through **`blitnoi.i18n.setHtmlDir`**: with it, a
request whose locale is written from right to left gets
`<html lang="ar" dir="rtl">`, and the browser lays the page out from the
right. Tier 1, the page's `<html>` attributes, nothing else.

## 2. Understanding the need

- **#552**, opened 2019-10-28, 34 👍, `type:enhancement`, `area:frontend`.
  The request is `dir="rtl"` on the page; the comments ask for it per app
  or per viewer, and note that `st.markdown` with `unsafe_allow_html` fixes
  one block but not the widgets, the sidebar or the alignment. No design
  from the maintainers.
- 1353's delivery gives `bn.ext.i18n.direction`, `"rtl"` for such a
  locale, and its guide shows wrapping content in `st.html(dir=...)`, which
  is #552's own workaround: the widgets and the sidebar stay left to right.
- Blitnoï's server already rewrites the page's `<html lang="en">` per
  request when `setHtmlLang` is on (`assets.rs`, `localized_index`), from
  the query parameter and `Accept-Language`, and keeps one page per tag.

## 3. Goals and non-goals

- **G1.** With the option, a page in a right-to-left locale is served with
  `dir="rtl"`, and the browser mirrors it: the sidebar on the right, text
  and labels aligned right, the widgets' controls mirrored where the
  browser does it.
- **G2.** A left-to-right locale gets no `dir` attribute: its page stays
  the one 1353 serves, byte for byte.
- **Non-goals.** Fixing what Streamlit's own CSS gets wrong under
  `dir="rtl"` (a chevron that does not flip, a chart library that ignores
  the direction): such fixes are Tier 3 and get their own specification
  from the reports that come in. A per-run direction chosen by the script:
  the direction follows the locale, which the script can set through
  1353's query parameter and `locale_selector`.

## 4. Functional requirements

- **FR-1.** `blitnoi.i18n.setHtmlDir` (bool, default `false`), in
  `[blitnoi.i18n]`, by `STREAMLIT_BLITNOI_I18N_SET_HTML_DIR`. It needs
  `blitnoi.i18n.setHtmlLang`; set alone, the server refuses to start with a
  message naming both options.
- **FR-2.** The direction of a locale is what CLDR says of its script,
  through the `icu` crate's locale directionality data, on the resolved
  tag 1353 chooses for the request (query parameter, then
  `Accept-Language`, then the default). `ar`, `he`, `fa`, `ur`, `ps`,
  `yi`, `ckb`, `dv` and `ug` are right to left; `ar-Latn` is not.
- **FR-3.** The page of a right-to-left locale has
  `<html lang="<tag>" dir="rtl">`; that of any other locale has
  `<html lang="<tag>">` exactly as 1353 serves it, and English has the
  stock page.
- **FR-4.** The rewritten page is cached per tag as 1353's is, ETag
  included: a browser that changes locale gets the other page.
- **FR-5.** `bn.ext.i18n.direction` keeps its meaning and agrees with the
  page's attribute for the same locale.
- **FR-6.** The static snapshots of 611 have no request locale and keep
  the stock `<html>` attributes. A direction for exports would come with a
  locale option of `blitnoi export`, in a later specification.

## 5. Compatibility requirements

- **C-1.** Without the option, the page is what 1353 serves, byte for byte.
- **C-2.** Streamlit ignores the option (K-5); a script needs nothing to
  run on both.

## 6. Documentation requirements

- **D-1.** A row in the option table of "Internationalization" in
  `docs/extensions.md`, and a paragraph "Right-to-left pages" with what the
  browser mirrors and what it does not, and the `direction` property for
  content the script draws itself.
- **D-2.** `docs/i18n.md` or the i18n guide, if one exists, gains the same
  paragraph.

## 7. Delivery (non-normative)

- `assets.rs`: `PageLangs` gains `set_dir: bool`; `localized_index`
  computes the direction with `icu::locale::LocaleDirectionality` and
  writes `dir="rtl"` after `lang`.
- `blitnoi-py/src/server.rs`: the tuple `page_langs` carries the flag.
- `_i18n.page_langs`: reads the option, checks FR-1.
- `_export`: the snapshot's page gets the attribute the same way.
- `tests/test_i18n_page_lang.py`: a request in `ar` gets `dir="rtl"`, one
  in `fr` does not, the option alone fails startup.

## 8. Acceptance criteria

1. With both options and `Accept-Language: ar`, the served page starts
   with `<html lang="ar" dir="rtl">`; with `fr`, with `<html lang="fr">`;
   with `en`, it is the stock page.
2. With `setHtmlLang` on and `setHtmlDir` off, the page in `ar` has no
   `dir` attribute.
3. `setHtmlDir` on and `setHtmlLang` off: the server exits with a message
   naming both.
4. In a browser test in `ar`, the sidebar is on the right of the viewport.
