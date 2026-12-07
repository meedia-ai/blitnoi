# The page's metadata

Search engines and the bots that draw a link's preview read the HTML the
server sends, and run no script ([specification](../specs/speci_issue_7648.md)).
Streamlit's page holds nothing but the framework's name: a shared link
previews as such, and an app is indexed so. The `blitnoi.meta.*` options give
the page what they read.

```toml
[blitnoi.meta]
title = "Sales dashboard"
description = "Weekly sales by region, updated every Monday."
url = "https://apps.example.org/sales"   # the app's public address
image = "assets/preview.png"             # or an https:// address
siteName = "Example Corp"
robots = "noindex"                       # an internal tool: not indexed
```

| Option | Environment variable | What it gives |
|---|---|---|
| `blitnoi.meta.title` | `STREAMLIT_BLITNOI_META_TITLE` | The page's `<title>`, `og:title`, `twitter:title` |
| `blitnoi.meta.description` | `STREAMLIT_BLITNOI_META_DESCRIPTION` | `description`, `og:description`, `twitter:description` |
| `blitnoi.meta.url` | `STREAMLIT_BLITNOI_META_URL` | `og:url`, `<link rel="canonical">` |
| `blitnoi.meta.image` | `STREAMLIT_BLITNOI_META_IMAGE` | `og:image`, `twitter:image`, and a large card |
| `blitnoi.meta.siteName` | `STREAMLIT_BLITNOI_META_SITE_NAME` | `og:site_name` |
| `blitnoi.meta.author` | `STREAMLIT_BLITNOI_META_AUTHOR` | `author` |
| `blitnoi.meta.robots` | `STREAMLIT_BLITNOI_META_ROBOTS` | `robots`, such as `noindex, nofollow` |

- **The preview image.** An address is used as it is. A file, PNG, JPEG,
  WebP or GIF, relative to the script's folder, is served at
  `_blitnoi/preview.png` (or its own extension), and needs `url`: previews
  fetch an image by its full address. 1200×630 pixels suits most networks.
- **The title** is the one crawlers read. Once the page runs, the tab shows
  what `st.set_page_config` gives, as on Streamlit.
- **No script.** Analytics and tag managers need one, which the page Blitnoï
  serves never gets ([policy](../specs/extensions_policy.md), Tier 1). Count
  visits on the server instead: `blitnoi.observability.metrics` counts the
  sessions and the runs by page.
