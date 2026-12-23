# Functional specification: the app installed on a home screen

| | |
|---|---|
| Source request | [streamlit/streamlit#16157](https://github.com/streamlit/streamlit/issues/16157), "Custom name and logo when installing my Streamlit app to mobile home screen" |
| Related requests | [#5673](https://github.com/streamlit/streamlit/issues/5673) (custom website metadata, 24 👍, closed), [#7648](https://github.com/streamlit/streamlit/issues/7648) (custom metadata, 11 👍, closed); the forum's "Changing the PWA / Add to Home screen app name" (2025-12), "Streamlit Cloud apps into PWAs" (2026-01) and "does pwa option only available when we host in streamlit cloud?" (2025-11) |
| Status | Delivered on 2026-10-01: the `blitnoi.manifest.*` options ([Extensions](../extensions/installed-app.md)); part of the round of the forum review ([evaluation](new_features.md#12-seventh-round-the-forum-review-of-2026-10-01)) |
| Date | 2026-10-01 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `00fa7d7` |
| Policy | [Blitnoï extensions policy](extensions_policy.md); amends Tier 1 to admit `<link>` and `<meta>` elements |
| Builds on | 6336: what Blitnoï adds to the page it serves |

---

## 1. Summary

Streamlit's page declares no web app manifest. A phone that adds an app to
its home screen names it after the page's title as it loads, which is the
framework's until the script sets one, and shows a screenshot or the
framework's icon; a desktop browser offers no "Install" at all. The
workarounds the forum tries, a manifest injected by a component or served
as a static file, fail: the browser reads the manifest the page declares
when it loads, before any script runs.

With **`blitnoi.manifest.name`**, Blitnoï serves a manifest and the app's
icon below `_blitnoi/`, and the page links to them, with the `<meta>`
elements iOS reads instead. The app installs under its own name and icon,
opens without the browser's bars, and takes the theme color for its frame.

## 2. Understanding the need

- **#16157**, opened 2026-07-24, 5 👍, open: the installed app shows
  "Streamlit" and Streamlit's logo; it proposes two parameters of
  `st.set_page_config`. **#5673** and **#7648** (35 👍 together) asked for
  the page's metadata, and were closed with `st.set_page_config`, which
  sets the title and the favicon but nothing a browser installs.
- **The forum.** Three threads in a year, the latest unanswered: "Both
  methods make the manifest visible ... but Chrome still shows Streamlit".
  One poster wraps the app in an iframe of another site, to have a
  manifest at all.
- **Why not `st.set_page_config`.** The manifest is read with the page,
  before the script runs, and is the same for every viewer: it belongs to
  the deployment, as `server.*` and `theme.*` do. A script cannot set the
  options (policy, K-4).

## 3. Goals and non-goals

- **G1.** An app installs under its name, short name and icon, on Android,
  iOS and the desktop browsers that install web apps.
- **G2.** The installed app opens as the deployment chooses: standalone by
  default, full screen, or in the browser.
- **G3.** Without the name, the page is Streamlit's, byte for byte, and no
  path is added.
- **Non-goals.** A service worker and offline use: the app needs its
  server. Several icon sizes generated from one image. Screenshots, shortcuts
  and the other members of the manifest. A manifest per page of a multipage
  app.

## 4. Functional requirements

- **FR-1. The options**, in `[blitnoi.manifest]`, not scriptable:

  | Option | Default | Manifest member |
  |---|---|---|
  | `name` | `""` | `name`; empty, no manifest |
  | `shortName` | the name | `short_name`, under the icon |
  | `description` | `""` | `description` |
  | `icon` | `""` | `icons`: a PNG or an SVG, relative to the script's folder |
  | `themeColor` | `""` | `theme_color`, and the page's `theme-color` |
  | `backgroundColor` | `""` | `background_color`, the splash screen's |
  | `display` | `"standalone"` | `display`: `"standalone"`, `"fullscreen"`, `"minimal-ui"` or `"browser"` |

- **FR-2. Checks**, when the server starts; each stops it with a message
  naming the option: another option set without `name`; a `display` not
  listed; an icon that is missing, not a PNG or an SVG, or a PNG whose
  header is not one; a color that is not a CSS color (a hexadecimal color,
  a name, or a function of numbers).
- **FR-3. The files.** The server serves, below `server.baseUrlPath`:
  - `_blitnoi/manifest.webmanifest`, `application/manifest+json`, whose
    `id`, `start_url` and `scope` are `../`, the app, relative to the
    manifest wherever the base path puts it; the icon's `sizes` is the PNG's
    width and height, `any` for an SVG;
  - `_blitnoi/app-icon.png` or `_blitnoi/app-icon.svg`, the icon's bytes.
  Both are revalidated at each use (`no-cache`, with an entity tag), as the
  page: their paths stay when the configuration changes. Behind the gate of
  `blitnoi.auth.required`, they are served to a viewer who signed in, as
  the page is.
- **FR-4. The page.** The head of the page Blitnoï serves gets, after the
  styles, elements marked `data-blitnoi-manifest`:
  - `<link rel="manifest" href="./_blitnoi/manifest.webmanifest"
    crossorigin="use-credentials">`, so that the gate lets it through;
  - `<meta name="application-name">` and
    `<meta name="apple-mobile-web-app-title">`, with the short name;
  - for `standalone` and `fullscreen`, `mobile-web-app-capable` and
    `apple-mobile-web-app-capable`;
  - with a theme color, `<meta name="theme-color">`;
  - with a PNG icon, `<link rel="apple-touch-icon">`; iOS takes no SVG.
  Every value is escaped. No script is added.
- **FR-5. The base path.** Under `server.baseUrlPath`, the links resolve
  below it, as the bundle's own relative links do.

## 5. Compatibility requirements

- **C-1.** Without `name`, the page and the paths are Streamlit's;
  `/_blitnoi/manifest.webmanifest` is the app's page, as any path the app
  does not have.
- **C-2.** The favicon and the page's title stay what `st.set_page_config`
  makes them.
- **C-3.** Streamlit ignores the options (K-5).

## 6. Policy amendment

Tier 1 admitted a `<style>` element and attributes of `<html>`. It now also
admits `<link>` and `<meta>` elements in the head, held to the same rules:
present only when an option asks for them, linking only to paths the server
itself serves below `_blitnoi/`, never a script.

## 7. Documentation requirements

- **D-1.** `docs/extensions.md`: a section "The installed app", with the
  options, what each platform reads, and the HTTPS requirement of
  installation; a row in the table.
- **D-2.** The README gains a row; the policy's Tier 1 its amendment.
- **D-3.** Two examples: an inspection checklist for the phone, with a PNG
  icon, and a wallboard opening full screen, with an SVG icon.

## 8. Delivery (non-normative)

- `_manifest.py`: the options' checks, the document, the head's elements;
  `cli._page_parts` passes them to the server, which gets `page_files`.
- `assets.rs`: `Assets::with_file`, below `_blitnoi/` only, and
  `no-cache` for Blitnoï's files.
- Tests: `test_manifest.py` (options, document, head, the files served
  with and without a base path), `test_manifest_browser.py` (Chromium's
  `Page.getAppManifest` and `Page.getInstallabilityErrors`).

## 9. Acceptance criteria

1. With a name and a 512×512 PNG icon, Chromium parses the manifest without
   errors and reports no installability error.
2. The manifest names the app, its short name and its icon's size, and is
   served as `application/manifest+json`, revalidated at each use.
3. Under `server.baseUrlPath = "apps/sales"`, the page, the manifest and
   the icon are served below it.
4. Without a name, the page is the stock one, and Chromium finds no
   manifest.
5. An icon without a name, a display not listed, or a color that would end
   its attribute stops the server.
