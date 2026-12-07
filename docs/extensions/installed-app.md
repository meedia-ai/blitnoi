# The installed app

A phone adds an app to its home screen, and a desktop browser installs it,
under the name, icon and colors of the app's web app manifest
([specification](../specs/speci_issue_16157.md)). Streamlit's page declares
none: the installed app is named after the page's title as it loaded, with
a screenshot for an icon. With `blitnoi.manifest.name`, Blitnoï serves a
manifest and the icon, and the page links to them.

```toml
[blitnoi.manifest]
name = "Site inspection"
shortName = "Inspect"          # under the icon; the name unless set
icon = "assets/icon.png"       # relative to the script's folder
themeColor = "#0e1117"         # the browser's frame
backgroundColor = "#ffffff"    # the splash screen
display = "standalone"         # or "fullscreen", "minimal-ui", "browser"
```

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.manifest.name` | `STREAMLIT_BLITNOI_MANIFEST_NAME` | `""`: no manifest |
| `blitnoi.manifest.shortName` | `STREAMLIT_BLITNOI_MANIFEST_SHORT_NAME` | the name |
| `blitnoi.manifest.description` | `STREAMLIT_BLITNOI_MANIFEST_DESCRIPTION` | `""` |
| `blitnoi.manifest.icon` | `STREAMLIT_BLITNOI_MANIFEST_ICON` | `""` |
| `blitnoi.manifest.themeColor` | `STREAMLIT_BLITNOI_MANIFEST_THEME_COLOR` | `""` |
| `blitnoi.manifest.backgroundColor` | `STREAMLIT_BLITNOI_MANIFEST_BACKGROUND_COLOR` | `""` |
| `blitnoi.manifest.display` | `STREAMLIT_BLITNOI_MANIFEST_DISPLAY` | `"standalone"` |

- **The icon.** A square PNG of 512 pixels serves every platform; Chrome
  wants one of 192 pixels at least. An SVG fits every size on Android and
  the desktop, but iOS takes a PNG only, and falls back to a screenshot.
- **HTTPS.** Browsers install only from a secure origin: HTTPS, or
  `localhost` while developing.
- **What is served.** `_blitnoi/manifest.webmanifest` and
  `_blitnoi/app-icon.png` (or `.svg`), below `server.baseUrlPath`,
  revalidated at each use. Behind the gate of `blitnoi.auth.required`, a
  viewer installs the app once signed in.
- **What the page gets.** The link to the manifest, the short name for
  iOS, the theme color, and the icon for iOS, as `<link>` and `<meta>`
  elements; no script.
- **Not included.** Offline use, which needs a service worker: an installed
  app still needs its server.

The options belong to the deployment, not to the script: the browser reads
the manifest with the page, before any script runs.
