# Functional specification: the page's metadata, for search engines and link previews

| | |
|---|---|
| Source request | [streamlit/streamlit#7648](https://github.com/streamlit/streamlit/issues/7648), "Insert custom metadata into streamlit applications" |
| Related requests | [#5673](https://github.com/streamlit/streamlit/issues/5673) (custom website metadata, 24 👍; its manifest half is [16157](speci_issue_16157.md)), the forum's "Streamlit: implementing real-world SEO" and "How to add Google Analytics or JS code in a Streamlit app?" (25k views) |
| Status | Delivered on 2026-10-01: the `blitnoi.meta.*` options ([Extensions](../extensions/page-metadata.md)); part of the round of the forum review ([evaluation](new_features.md#12-seventh-round-the-forum-review-of-2026-10-01)) |
| Date | 2026-10-01 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `6752027` |
| Policy | [Blitnoï extensions policy](extensions_policy.md); Tier 1, as amended by 16157, and the title of P-4 |
| Builds on | 16157: `<meta>` and `<link>` elements of the head, and files served below `_blitnoi/` |

---

## 1. Summary

Search engines and the bots that draw a link's preview, in a chat, a mail or
a social network, read the HTML a server sends, and most of them run no
script. Streamlit's page holds nothing but its title, the framework's name;
what `st.set_page_config` sets comes later, from a script. A shared link to
an app previews as "Streamlit", with no description and no image, and a
search engine indexes it the same way. #7648 asks for "a description and my
metadata to be visible in google"; the forum asks how to get them, and the
answers inject HTML from a component, which lands in an iframe that no
crawler reads.

The `blitnoi.meta.*` options give the page Blitnoï serves its title, a
description, the Open Graph and Twitter card elements, a preview image, the
canonical URL and instructions to robots. Tier 1: elements of the head and a
title, never a script.

## 2. Understanding the need

- **#7648**, 11 👍, closed "completed" with `st.set_page_config`, which sets
  the tab's title and icon once the script runs, not what crawlers read.
  **#5673**, 24 👍, asked for the same metadata through the manifest's
  members.
- **The forum's most viewed related thread** asks for Google Analytics:
  a script. The policy forbids scripts in the page Blitnoï serves, and the
  owner of the project confirmed it for Blitnoï's own pages. This
  specification takes the half of the need that needs no script, which is
  also the half that crawlers read.
- **Why options.** As for the manifest, the head is read before any script
  runs, and is the same for every viewer: it belongs to the deployment. A
  script cannot set the options (K-4).

## 3. Goals and non-goals

- **G1.** A shared link to the app previews with its title, description and
  image, on the networks that read Open Graph or Twitter cards.
- **G2.** A search engine indexes the app's title and description, or does
  not index it at all, as the deployment chooses.
- **G3.** Without options, the page is Streamlit's, byte for byte.
- **Non-goals.** Scripts in the head: analytics, tags, widgets (policy,
  Tier 1). A title per page of a multipage app, which crawlers would need a
  server-side route for. Structured data (JSON-LD), a script element by
  its tag. A sitemap.

## 4. Functional requirements

- **FR-1. The options**, in `[blitnoi.meta]`, all `""` by default, none
  scriptable:

  | Option | What it gives |
  |---|---|
  | `title` | The page's `<title>`, `og:title`, `twitter:title` |
  | `description` | `<meta name="description">`, `og:description`, `twitter:description` |
  | `url` | The app's public address: `og:url`, `<link rel="canonical">`, and the base of a preview file's address |
  | `image` | `og:image`, `twitter:image`: an `https://` or `http://` address, or a PNG, JPEG, WebP or GIF file relative to the script's folder |
  | `siteName` | `og:site_name` |
  | `author` | `<meta name="author">` |
  | `robots` | `<meta name="robots">`, such as `noindex, nofollow` |

- **FR-2. Checks**, when the server starts, each stopping it with a message
  naming the option: a `url` that is not an `http(s)://` address; an
  `image` file that is missing or of another type; an `image` file without
  `url`, since previews fetch an image by its full address.
- **FR-3. The title.** With `title`, the `<title>` of the page Blitnoï serves
  is it, escaped, in place of the framework's name (P-4). The frontend
  still sets the tab's title as the app asks, with `st.set_page_config`.
- **FR-4. The head.** With any option set, the head gets, after the other
  additions, `<meta>` elements marked `data-blitnoi-meta`, each only when its
  value is set: those of FR-1, `og:type` = `website`, and `twitter:card`,
  `summary_large_image` with an image, `summary` without; with `url`, a
  `<link rel="canonical">`. Every value is escaped; no script is added.
- **FR-5. The preview file.** A file `image` is served at
  `_blitnoi/preview.<ext>`, below `server.baseUrlPath`, revalidated at each
  use, and its address in the head is `url` followed by that path.

## 5. Compatibility requirements

- **C-1.** Without options, the page and the paths are Streamlit's.
- **C-2.** The tab's title, the favicon and `st.set_page_config` behave as
  on Streamlit once the page runs.
- **C-3.** Streamlit ignores the options (K-5).

## 6. Documentation requirements

- **D-1.** `docs/extensions.md`: a section "The page's metadata", with the
  options, what reads them, and why no script; a row in the table.
- **D-2.** The README gains a row.
- **D-3.** Two examples: a public report that previews well, and an
  internal tool that robots must not index.

## 7. Delivery (non-normative)

- `_page_meta.py`: the checks, the head's elements, the title;
  `cli._page_parts` passes them to the server.
- `assets.rs`: `Assets::with_title`.
- Tests: `test_page_meta.py`, the options and the page served.

## 8. Acceptance criteria

1. With `title`, `description` and `url`, the served page's `<title>` is
   the title, and its head carries the description, Open Graph and Twitter
   elements and the canonical link; but for them, it is the bundle's page.
2. With an image file and `url`, the preview's address is
   `<url>/_blitnoi/preview.png`, and the server serves the file there.
3. An image file without `url` stops the server.
4. Without options, the page is the bundle's.
