// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! In-memory store for the frontend bundle.
//!
//! Text files are also served compressed, with Brotli or gzip, to browsers
//! that accept it: the frontend's scripts shrink about four times. The
//! server has every file compressed once, in the background, as it starts:
//! the page's own files first, then the chunks it loads later. A file asked
//! for before its turn goes as it is.
//!
//! Once compressed, a file named after its content is kept compressed
//! only: browsers ask for the scripts and styles with `Accept-Encoding`,
//! and the bundle as it is, 26 MiB, would stay in memory for the requests
//! that never come. The first request without it, if one comes, has the
//! file decompressed, and kept from then on.

use std::collections::{HashMap, HashSet, VecDeque};
use std::fs;
use std::hash::{DefaultHasher, Hash as _, Hasher as _};
use std::io::{self, Write as _};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock, PoisonError, Weak, mpsc};

use axum::body::Bytes;
use axum::http::HeaderValue;

pub(crate) const INDEX: &str = "index.html";

/// Content-hashed bundles are cached for a year, as Streamlit does.
const IMMUTABLE: &str = "public, immutable, max-age=31536000";
const NO_CACHE: &str = "no-cache";

/// Smaller files gain too little from compression to be worth it.
const MIN_COMPRESSED_BYTES: usize = 1024;
/// Quality 5 compresses twice as fast as 6 with well under 1% more encoded
/// bytes on JavaScript bundles, ensuring the entry module graph is compressed
/// within milliseconds of startup.
const BROTLI_QUALITY: i32 = 5;
const BROTLI_WINDOW: u32 = 22;
/// Brotli's smallest window.
const BROTLI_MIN_WINDOW: u32 = 10;
const GZIP_LEVEL: u32 = 6;

/// A content coding the browser accepts, in the order Blitnoï prefers them.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Encoding {
    Brotli,
    Gzip,
}

impl Encoding {
    /// The value of `Content-Encoding`.
    pub(crate) const fn name(self) -> &'static str {
        match self {
            Self::Brotli => "br",
            Self::Gzip => "gzip",
        }
    }

    const fn token(self) -> &'static str {
        self.name()
    }

    /// The encoding Blitnoï prefers among those `accept_encoding` takes.
    pub(crate) fn accepted(accept_encoding: &str) -> Option<Self> {
        [Self::Brotli, Self::Gzip]
            .into_iter()
            .find(|encoding| accepts(accept_encoding, encoding.token()))
    }
}

/// A static file held in memory with its precomputed response headers.
#[expect(
    clippy::partial_pub_fields,
    reason = "responses read the headers; the compressed bodies stay the asset's own"
)]
pub(crate) struct Asset {
    /// The file as it is; `None` once only its compressed forms are kept.
    body: Mutex<Option<Bytes>>,
    /// Its size as it is.
    len: usize,
    /// Whether the file as it is goes once it is compressed: the files
    /// named after their content, which the pages Blitnoï builds never read.
    sheds_body: bool,
    pub content_type: HeaderValue,
    pub etag: HeaderValue,
    pub cache_control: HeaderValue,
    /// Whether the file is text worth compressing.
    pub compressible: bool,
    compressing: AtomicBool,
    /// The compressed bodies, once made; empty where compression does not
    /// make the file smaller.
    brotli: OnceLock<Bytes>,
    gzip: OnceLock<Bytes>,
    brotli_etag: HeaderValue,
    gzip_etag: HeaderValue,
}

/// What to send of a file: its body, which shares the file's buffer, its
/// encoding if compressed, and its entity tag.
pub(crate) struct Representation<'a> {
    pub body: Bytes,
    pub encoding: Option<Encoding>,
    pub etag: &'a HeaderValue,
}

impl Asset {
    #[expect(
        clippy::expect_used,
        reason = "hex digests and MIME types are valid header values"
    )]
    fn new(path: &str, body: Bytes) -> Self {
        let mime = mime_guess::from_path(path).first_or_octet_stream();
        let essence = mime.essence_str();
        let text = essence.starts_with("text/")
            || essence == "application/javascript"
            || essence == "application/json";
        let content_type = if text {
            format!("{essence}; charset=utf-8")
        } else {
            essence.to_owned()
        };
        #[expect(
            clippy::case_sensitive_file_extension_comparisons,
            reason = "case-sensitive, as bundlers name their source maps"
        )]
        let compressible = (text
            || essence == "image/svg+xml"
            || essence == "application/manifest+json"
            || essence == "application/wasm"
            || path.ends_with(".map"))
            && body.len() >= MIN_COMPRESSED_BYTES;

        // Stable for a given binary, so ETags survive restarts of the same build.
        let mut hasher = DefaultHasher::new();
        body.hash(&mut hasher);
        let digest = hasher.finish();
        let etag = |suffix: &str| {
            HeaderValue::from_str(&format!("\"{digest:016x}{suffix}\""))
                .expect("hex digest is a valid header")
        };

        #[expect(
            clippy::case_sensitive_file_extension_comparisons,
            reason = "case-sensitive, as Streamlit's `str.endswith`"
        )]
        // Blitnoï's own files keep their paths from one configuration to the
        // next: browsers check them each time, as the page.
        let cache_control = if path.ends_with(".html")
            || path == "manifest.json"
            || path.starts_with(BLITNOI_PREFIX)
        {
            NO_CACHE
        } else {
            IMMUTABLE
        };

        Self {
            len: body.len(),
            sheds_body: compressible && cache_control == IMMUTABLE,
            body: Mutex::new(Some(body)),
            content_type: HeaderValue::from_str(&content_type)
                .expect("MIME type is a valid header"),
            etag: etag(""),
            cache_control: HeaderValue::from_static(cache_control),
            compressible,
            compressing: AtomicBool::new(false),
            brotli: OnceLock::new(),
            gzip: OnceLock::new(),
            // Changing quality changes the encoded representation's bytes.
            brotli_etag: etag(&format!("-br-q{BROTLI_QUALITY}")),
            gzip_etag: etag("-gzip"),
        }
    }

    /// The file as it is, which shares its buffer. A file kept compressed
    /// only is decompressed, and kept as it is from then on: who asked for
    /// it once asks again.
    pub(crate) fn body(&self) -> Bytes {
        let mut body = self.body.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(body) = &*body {
            return body.clone();
        }
        // Its own encoders made them: one of the two decodes to the file.
        let restore = |compressed: &OnceLock<Bytes>,
                       decompress: fn(&[u8], usize) -> io::Result<Vec<u8>>| {
            let compressed = compressed.get().filter(|made| !made.is_empty())?;
            decompress(compressed, self.len)
                .ok()
                .filter(|restored| restored.len() == self.len)
        };
        let restored = restore(&self.brotli, brotli_decompress)
            .or_else(|| restore(&self.gzip, gzip_decompress))
            .map(Bytes::from)
            .unwrap_or_default();
        *body = Some(restored.clone());
        restored
    }

    /// Whether the file is held as it is, not only compressed.
    #[cfg(test)]
    fn holds_body(&self) -> bool {
        self.body
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_some()
    }

    /// Whether `tag`, from `If-None-Match`, names this file in any of its
    /// encodings: they all hold the same content.
    pub(crate) fn has_etag(&self, tag: &[u8]) -> bool {
        [&self.etag, &self.brotli_etag, &self.gzip_etag]
            .iter()
            .any(|etag| etag.as_bytes() == tag)
    }

    /// What to send to a browser whose `Accept-Encoding` is
    /// `accept_encoding`: the file compressed in the best encoding it takes
    /// that is ready, or else the file as it is.
    pub(crate) fn representation(&self, accept_encoding: Option<&str>) -> Representation<'_> {
        let accepted = |encoding: Encoding| {
            accept_encoding.is_some_and(|value| accepts(value, encoding.token()))
        };
        for (encoding, body, etag) in [
            (Encoding::Brotli, &self.brotli, &self.brotli_etag),
            (Encoding::Gzip, &self.gzip, &self.gzip_etag),
        ] {
            if let Some(body) = body.get().filter(|body| !body.is_empty())
                && accepted(encoding)
            {
                return Representation {
                    body: body.clone(),
                    encoding: Some(encoding),
                    etag,
                };
            }
        }
        Representation {
            body: self.body(),
            encoding: None,
            etag: &self.etag,
        }
    }

    /// Whether the file should be compressed for a browser that sent
    /// `accept_encoding`: it is text, not compressed yet nor waiting to be,
    /// and the browser takes a compressed encoding.
    pub(crate) fn wants_compressing(&self, accept_encoding: Option<&str>) -> bool {
        self.compressible
            && !self.compressing.load(Ordering::Relaxed)
            && self.brotli.get().is_none()
            && accept_encoding.is_some_and(|value| {
                accepts(value, Encoding::Brotli.token()) || accepts(value, Encoding::Gzip.token())
            })
    }

    /// Has the file compressed in the background, after the files queued
    /// before it: one thread compresses them in turn.
    pub(crate) fn compress_in_background(self: &Arc<Self>) {
        // Compressed together, as a page's first visit asks for its files,
        // each would hold an encoder's memory, which the allocator keeps.
        // The queue holds the files weakly: those of a server gone meanwhile
        // are skipped.
        static QUEUE: OnceLock<Option<mpsc::Sender<Weak<Asset>>>> = OnceLock::new();
        if !self.compressible || self.compressing.swap(true, Ordering::Relaxed) {
            return;
        }
        let queue = QUEUE.get_or_init(|| {
            let (queue, files) = mpsc::channel::<Weak<Self>>();
            let shared = Arc::new(Mutex::new(files));
            let mut started = false;
            for worker in 0..2_u8 {
                let shared = Arc::clone(&shared);
                if std::thread::Builder::new()
                    .name(format!("blitnoi-compress-{worker}"))
                    .spawn(move || {
                        loop {
                            let Ok(first) =
                                shared.lock().unwrap_or_else(PoisonError::into_inner).recv()
                            else {
                                break;
                            };
                            let mut next = Some(first);
                            while let Some(waiting) = next {
                                if let Some(file) = waiting.upgrade() {
                                    file.compress();
                                }
                                next = shared
                                    .lock()
                                    .unwrap_or_else(PoisonError::into_inner)
                                    .try_recv()
                                    .ok();
                            }
                            // The queue is empty: the bundle is compressed, or
                            // a burst of late files is.
                            release_freed_memory();
                        }
                    })
                    .is_ok()
                {
                    started = true;
                }
            }
            started.then_some(queue)
        });
        if let Some(queue) = queue {
            // Without the thread, files go as they are.
            drop(queue.send(Arc::downgrade(self)));
        }
    }

    /// Compresses the file in every encoding, once; blocks while it does.
    pub(crate) fn compress(&self) {
        if !self.compressible {
            return;
        }
        self.compressing.store(true, Ordering::Relaxed);
        let body = self.body();
        let smaller = |compressed: Vec<u8>| {
            // Not worth the browser's time if it barely shrinks.
            if compressed.len().saturating_mul(10) < self.len.saturating_mul(9) {
                // Encoders reserve for the input size. Keep only the encoded
                // bytes for the lifetime of the server, not that spare room.
                Bytes::from(compressed.into_boxed_slice())
            } else {
                Bytes::new()
            }
        };
        let brotli = self
            .brotli
            .get_or_init(|| brotli_compress(&body).map_or_else(|_| Bytes::new(), smaller));
        let gzip = self
            .gzip
            .get_or_init(|| gzip_compress(&body).map_or_else(|_| Bytes::new(), smaller));
        // Every browser that names an encoding now gets a compressed form.
        if self.sheds_body && !brotli.is_empty() && !gzip.is_empty() {
            *self.body.lock().unwrap_or_else(PoisonError::into_inner) = None;
        }
    }
}

/// Gives the system back what the encoders and the files let go of, which
/// glibc would keep for the process: some tens of megabytes at startup.
fn release_freed_memory() {
    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    // SAFETY: malloc_trim only returns free heap pages to the system; it
    // takes the allocator's own locks and touches no live allocation.
    unsafe {
        libc::malloc_trim(0);
    }
}

fn brotli_decompress(data: &[u8], len: usize) -> io::Result<Vec<u8>> {
    let mut out = Vec::with_capacity(len);
    brotli::BrotliDecompress(&mut &*data, &mut out)?;
    Ok(out)
}

fn gzip_decompress(data: &[u8], len: usize) -> io::Result<Vec<u8>> {
    let mut out = Vec::with_capacity(len);
    io::Read::read_to_end(&mut flate2::read::GzDecoder::new(data), &mut out)?;
    Ok(out)
}

#[expect(
    clippy::integer_division,
    reason = "a third of the input, rounded down, is only a capacity hint"
)]
fn brotli_compress(data: &[u8]) -> io::Result<Vec<u8>> {
    // A window no larger than the file, and its size told: the encoder then
    // sizes its tables to the file, and the memory it takes, which the
    // allocator keeps once freed, stays small.
    let params = brotli::enc::BrotliEncoderParams {
        quality: BROTLI_QUALITY,
        lgwin: brotli_window(data.len()),
        size_hint: data.len(),
        ..Default::default()
    };
    let mut out = Vec::with_capacity(data.len() / 3);
    brotli::BrotliCompress(&mut &*data, &mut out, &params)?;
    Ok(out)
}

/// The smallest Brotli window, as a power of two, that holds `len` bytes,
/// within the sizes Brotli allows.
fn brotli_window(len: usize) -> i32 {
    // leading_zeros is at most usize::BITS: the subtraction never saturates.
    let bits = usize::BITS.saturating_sub(len.saturating_sub(1).leading_zeros());
    // At most BROTLI_WINDOW (22), so the cast cannot wrap.
    bits.clamp(BROTLI_MIN_WINDOW, BROTLI_WINDOW).cast_signed()
}

#[expect(
    clippy::integer_division,
    reason = "a third of the input, rounded down, is only a capacity hint"
)]
fn gzip_compress(data: &[u8]) -> io::Result<Vec<u8>> {
    let mut encoder = flate2::write::GzEncoder::new(
        Vec::with_capacity(data.len() / 3),
        flate2::Compression::new(GZIP_LEVEL),
    );
    encoder.write_all(data)?;
    encoder.finish()
}

/// Whether an `Accept-Encoding` value takes the content coding `token`:
/// named, or through `*`, without `q=0` (RFC 9110, 12.5.3).
pub(crate) fn accepts(accept_encoding: &str, token: &str) -> bool {
    let mut named = None;
    let mut any = None;
    for item in accept_encoding.split(',') {
        let mut parts = item.split(';');
        let coding = parts.next().unwrap_or_default().trim();
        let weight = parts
            .find_map(|part| {
                let part = part.trim();
                part.strip_prefix("q=").or_else(|| part.strip_prefix("Q="))
            })
            .map_or(1.0, |q| q.trim().parse::<f32>().unwrap_or(0.0));
        if coding.eq_ignore_ascii_case(token) {
            named = Some(weight);
        } else if coding == "*" {
            any = Some(weight);
        } else {
            // Another coding, which says nothing of this one.
        }
    }
    named.or(any).is_some_and(|weight| weight > 0.0)
}

/// The frontend bundle, loaded once and served from memory.
pub struct Assets {
    files: HashMap<String, Arc<Asset>>,
    /// What each page declares as its language, when Blitnoï asks for it.
    langs: Option<PageLangs>,
    /// The page in each language asked for so far, by tag.
    localized: Mutex<HashMap<String, Arc<Asset>>>,
}

impl std::fmt::Debug for Assets {
    /// The paths of the files, not their bodies.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let mut paths: Vec<&str> = self.files.keys().map(String::as_str).collect();
        paths.sort_unstable();
        f.debug_struct("Assets")
            .field("files", &paths)
            .field("langs", &self.langs)
            .finish_non_exhaustive()
    }
}

/// What the page Blitnoï serves declares in `<html lang>`.
///
/// It is set when `blitnoi.i18n.setHtmlLang` asks for it
/// (`docs/specs/speci_issue_1353.md`, FR-18), with the app's locales, as
/// BCP 47 tags, the default one, and the query parameter that carries a
/// locale, empty for none. With `set_dir`, `blitnoi.i18n.setHtmlDir`, the page of a
/// locale written from right to left declares `dir="rtl"` too
/// (`docs/specs/speci_issue_552.md`, FR-3).
#[derive(Clone, Debug, Default)]
pub struct PageLangs {
    pub available: Vec<String>,
    pub default: String,
    pub query_param: String,
    pub set_dir: bool,
}

/// Whether a locale's script is written from right to left, as CLDR says
/// of the tag's likely script (`docs/specs/speci_issue_552.md`, FR-2):
/// `ar`, `he`, `fa` and `ur` are, `ar-Latn` is not. The extended data
/// knows the rarer languages, such as `yi`, that the common data leaves
/// out.
fn is_right_to_left(tag: &str) -> bool {
    icu_locale::LanguageIdentifier::try_from_str(tag)
        .is_ok_and(|id| icu_locale::LocaleDirectionality::new_extended().is_right_to_left(&id))
}

/// The attribute of the bundle's page, which says English.
const STOCK_LANG: &[u8] = b"<html lang=\"en\">";
/// How many localized pages are kept: browsers may send any tag.
const MAX_LOCALIZED: usize = 64;

/// A BCP 47 tag in its canonical case, or `None` when it is not one.
fn normalize_tag(tag: &str) -> Option<String> {
    let tag = tag.trim();
    let mut parts = tag.split(['-', '_']);
    let language = parts.next()?;
    if !(2..=8).contains(&language.len())
        || language.len() == 4
        || !language.bytes().all(|b| b.is_ascii_alphabetic())
    {
        return None;
    }
    let mut out = String::with_capacity(tag.len());
    out.push_str(language);
    out.make_ascii_lowercase();
    for part in parts {
        if part.is_empty() || part.len() > 8 || !part.bytes().all(|b| b.is_ascii_alphanumeric()) {
            return None;
        }
        out.push('-');
        let title = part.len() == 4 && part.bytes().all(|b| b.is_ascii_alphabetic());
        let upper =
            part.len() == 2 || (part.len() == 3 && part.bytes().all(|b| b.is_ascii_digit()));
        for (index, letter) in part.chars().enumerate() {
            out.push(if upper || (title && index == 0) {
                letter.to_ascii_uppercase()
            } else {
                letter.to_ascii_lowercase()
            });
        }
    }
    Some(out)
}

fn language_of(tag: &str) -> &str {
    tag.split('-').next().unwrap_or(tag)
}

impl PageLangs {
    /// Whether `tag` is one of the app's locales, or of their languages.
    fn matches(&self, tag: &str) -> bool {
        self.available
            .iter()
            .any(|available| available == tag || language_of(available) == language_of(tag))
    }

    /// The language of a page request: the query parameter's locale if the
    /// app has it, else the first of the Accept-Language header's that it
    /// has, by weight, else the default (FR-7 and FR-18). An app without
    /// catalogs takes the browser's first language as it is.
    fn choose(&self, query: Option<&str>, accept_language: Option<&str>) -> String {
        if !self.query_param.is_empty() {
            let asked = query
                .into_iter()
                .flat_map(|query| query.split('&'))
                .filter_map(|pair| pair.split_once('='))
                .find(|(name, _)| *name == self.query_param)
                .and_then(|(_, value)| normalize_tag(value));
            if let Some(tag) = asked.filter(|tag| self.matches(tag)) {
                return tag;
            }
        }
        let catalogs = self.available.iter().any(|tag| *tag != self.default);
        let mut best: Option<(f32, String)> = None;
        for item in accept_language
            .into_iter()
            .flat_map(|header| header.split(','))
        {
            let mut fields = item.split(';');
            let raw_tag = fields.next().unwrap_or_default();
            let Some(weight) = fields
                .find_map(|field| field.trim().strip_prefix("q="))
                .map_or(Some(1.0_f32), |weight| weight.trim().parse().ok())
            else {
                continue;
            };
            // Only a higher positive weight can replace the first match.
            // Lower weights and ties need no tag normalization or allocation.
            if weight > 0.0
                && best.as_ref().is_none_or(|(chosen, _)| weight > *chosen)
                && let Some(tag) = normalize_tag(raw_tag)
                && (!catalogs || self.matches(&tag))
            {
                best = Some((weight, tag));
            }
        }
        best.map_or_else(|| self.default.clone(), |(_, tag)| tag)
    }
}

impl Assets {
    /// Loads every file under `dir`, keyed by its `/`-separated relative path.
    ///
    /// # Errors
    ///
    /// When `dir` cannot be read, or has no `index.html`.
    pub fn load(dir: impl AsRef<Path>) -> io::Result<Self> {
        let dir = dir.as_ref();
        let mut files = Vec::new();
        collect(dir, dir, &mut files)?;
        let assets = Self::from_files(files);
        if assets.get(INDEX).is_none() {
            return Err(io::Error::new(
                io::ErrorKind::NotFound,
                format!("no {INDEX} in {}", dir.display()),
            ));
        }
        Ok(assets)
    }

    /// Builds the store from `(relative path, content)` pairs.
    pub fn from_files(files: impl IntoIterator<Item = (String, Bytes)>) -> Self {
        let files = files
            .into_iter()
            .map(|(path, body)| {
                let asset = Arc::new(Asset::new(&path, body));
                (path, asset)
            })
            .collect();
        Self {
            files,
            langs: None,
            localized: Mutex::default(),
        }
    }

    /// Has every file compressed in the background, so that no browser
    /// gets one as it is after the first seconds: the page first, then the
    /// files it names, in its order, then the chunks loaded on demand.
    pub fn compress_in_background(&self) {
        for (_, asset) in self.in_compression_order() {
            asset.compress_in_background();
        }
    }

    /// The files worth compressing, with their paths, in the order
    /// `compress_in_background` queues them.
    #[expect(
        clippy::case_sensitive_file_extension_comparisons,
        reason = "bundler source maps end with lowercase .map"
    )]
    fn in_compression_order(&self) -> Vec<(&str, &Arc<Asset>)> {
        let page = self.files.get(INDEX).map(|index| index.body());
        let named = |path: &str| {
            page.as_ref()?
                .windows(path.len())
                .position(|window| window == path.as_bytes())
        };
        let mut entry_scripts: Vec<(usize, &str)> = self
            .files
            .keys()
            .filter_map(|path| named(path).map(|at| (at, path.as_str())))
            .collect();
        entry_scripts.sort_unstable_by_key(|(at, _)| *at);
        let mut visited: HashSet<String> = entry_scripts
            .iter()
            .map(|(_, path)| (*path).to_owned())
            .collect();
        let mut queue: VecDeque<String> = entry_scripts
            .iter()
            .filter(|(_, path)| path.starts_with("static/js/") && path.ends_with(".js"))
            .map(|(_, path)| (*path).to_owned())
            .collect();
        let mut imported_order: HashMap<String, usize> = HashMap::new();
        while let Some(current) = queue.pop_front() {
            let Some(asset) = self.files.get(&current) else {
                continue;
            };
            for dep in static_js_imports(&asset.body()) {
                if self.files.contains_key(&dep) && visited.insert(dep.clone()) {
                    let order = imported_order.len();
                    imported_order.insert(dep.clone(), order);
                    queue.push_back(dep);
                }
            }
        }
        let mut files: Vec<_> = self
            .files
            .iter()
            .filter(|(_, asset)| asset.compressible)
            .map(|(path, asset)| {
                let turn = if path == INDEX {
                    (0, 0, "")
                } else if let Some(at) = named(path) {
                    (1, at, "")
                } else if let Some(&seq) = imported_order.get(path.as_str()) {
                    (2, seq, "")
                } else if path.ends_with(".map") {
                    (4, 0, path.as_str())
                } else {
                    (3, 0, path.as_str())
                };
                (turn, path.as_str(), asset)
            })
            .collect();
        files.sort_unstable_by(|a, b| a.0.cmp(&b.0));
        files
            .into_iter()
            .map(|(_, path, asset)| (path, asset))
            .collect()
    }

    pub(crate) fn get(&self, path: &str) -> Option<&Arc<Asset>> {
        self.files.get(path)
    }

    /// The file whose path starts with `prefix` and ends with `suffix`: the
    /// bundle names its media by their content, which changes with a version.
    pub(crate) fn find(&self, prefix: &str, suffix: &str) -> Option<&Arc<Asset>> {
        self.files
            .iter()
            .filter(|(path, _)| path.starts_with(prefix) && path.ends_with(suffix))
            .min_by_key(|(path, _)| path.as_str())
            .map(|(_, asset)| asset)
    }

    /// Makes the page declare the language of each request (FR-18).
    #[must_use]
    pub fn with_page_langs(mut self, langs: PageLangs) -> Self {
        self.langs = Some(langs);
        self
    }

    /// The page in the language of this request, when `asset` is the page
    /// and Blitnoï declares its language, unless it is the bundle's own
    /// English: the same page, with only `lang` changed.
    pub(crate) fn localized_index(
        &self,
        asset: &Arc<Asset>,
        query: Option<&str>,
        accept_language: Option<&str>,
    ) -> Option<Arc<Asset>> {
        let langs = self.langs.as_ref()?;
        if !Arc::ptr_eq(asset, self.files.get(INDEX)?) {
            return None;
        }
        let lang = langs.choose(query, accept_language);
        if lang == "en" {
            return None;
        }
        if let Some(page) = self
            .localized
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(&lang)
        {
            return Some(Arc::clone(page));
        }
        // Built outside the lock: two first requests may build the page
        // twice, and the first one built is kept.
        let page = &asset.body();
        let at = page
            .windows(STOCK_LANG.len())
            .position(|window| window == STOCK_LANG)?;
        // The direction goes with the language, and only when it is not
        // the browser's default (552, FR-3): a left-to-right page is 1353's.
        let dir = if langs.set_dir && is_right_to_left(&lang) {
            " dir=\"rtl\""
        } else {
            ""
        };
        let body = splice(
            page,
            at,
            at.checked_add(STOCK_LANG.len())?,
            format!("<html lang=\"{lang}\"{dir}>").as_bytes(),
        )?;
        let built_page = Arc::new(Asset::new(INDEX, Bytes::from(body)));
        let mut localized = self
            .localized
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if let Some(built) = localized.get(&lang) {
            return Some(Arc::clone(built));
        }
        if localized.len() < MAX_LOCALIZED {
            localized.insert(lang, Arc::clone(&built_page));
        }
        drop(localized);
        Some(built_page)
    }

    /// Adds `html` at the start of the head of `index.html`, before the
    /// page's scripts, as a script that must run before them; at the end of
    /// the head when the page has no `<head>` tag.
    #[must_use]
    pub fn with_head_start_html(mut self, html: &str) -> Self {
        if let Some(index) = self.files.get(INDEX) {
            let page = &index.body();
            let Some(at) = page
                .windows(HEAD_START.len())
                .position(|window| window == HEAD_START)
            else {
                return self.with_head_html(html);
            };
            let Some(body) = at
                .checked_add(HEAD_START.len())
                .and_then(|after| splice(page, after, after, html.as_bytes()))
            else {
                return self;
            };
            let spliced = Arc::new(Asset::new(INDEX, Bytes::from(body)));
            self.files.insert(INDEX.to_owned(), spliced);
        }
        self
    }

    /// Adds a file of Blitnoï's own, served below `_blitnoi/` as the bundle's
    /// files are: the web app manifest and its icon
    /// (`docs/specs/speci_issue_16157.md`, FR-3). A path outside `_blitnoi/`
    /// is refused, as it could replace a file of the bundle.
    ///
    /// # Panics
    ///
    /// When `path` is not below `_blitnoi/`.
    #[must_use]
    pub fn with_file(mut self, path: &str, body: Bytes) -> Self {
        assert!(
            path.starts_with(BLITNOI_PREFIX) && !path.contains(".."),
            "Blitnoï's files go below {BLITNOI_PREFIX}, not at {path}"
        );
        self.files
            .insert(path.to_owned(), Arc::new(Asset::new(path, body)));
        self
    }

    /// Gives `index.html` the title `title`, HTML-escaped already, in place
    /// of its own: what search engines and link previews read, which run no
    /// script (`docs/specs/speci_issue_7648.md`, FR-3). The frontend still
    /// sets the tab's title as the app asks.
    #[must_use]
    pub fn with_title(mut self, title: &str) -> Self {
        if let Some(index) = self.files.get(INDEX) {
            let page = &index.body();
            let Some(start) = page
                .windows(TITLE_START.len())
                .position(|window| window == TITLE_START)
            else {
                return self;
            };
            let Some(body) = start.checked_add(TITLE_START.len()).and_then(|from| {
                let length = page
                    .get(from..)?
                    .windows(TITLE_END.len())
                    .position(|window| window == TITLE_END)?;
                splice(page, from, from.checked_add(length)?, title.as_bytes())
            }) else {
                return self;
            };
            let titled = Arc::new(Asset::new(INDEX, Bytes::from(body)));
            self.files.insert(INDEX.to_owned(), titled);
        }
        self
    }

    /// Adds `html` at the end of the head of `index.html`, as a style Blitnoï
    /// adds to the page: the page and its entity tag change with it.
    #[must_use]
    pub fn with_head_html(mut self, html: &str) -> Self {
        if let Some(index) = self.files.get(INDEX) {
            let page = &index.body();
            let at = page
                .windows(HEAD_END.len())
                .position(|window| window == HEAD_END)
                .unwrap_or(page.len());
            let Some(body) = splice(page, at, at, html.as_bytes()) else {
                return self;
            };
            let spliced = Arc::new(Asset::new(INDEX, Bytes::from(body)));
            self.files.insert(INDEX.to_owned(), spliced);
        }
        self
    }
}

/// Static relative imports (`"./chunk.js"`, excluding dynamic `import("./chunk.js")`)
/// inside a bundled `static/js/` module.
fn static_js_imports(source: &[u8]) -> Vec<String> {
    let mut imports = Vec::new();
    let mut cursor = 0_usize;
    while let Some(rest) = source.get(cursor..) {
        let Some(found) = rest.windows(3).position(|window| window == b"\"./") else {
            break;
        };
        let quote_pos = cursor.saturating_add(found);
        let is_dynamic = quote_pos > 0
            && source
                .get(quote_pos.saturating_sub(1))
                .is_some_and(|&prev| prev == b'(');
        let name_start = quote_pos.saturating_add(3);
        let Some(after) = source.get(name_start..) else {
            break;
        };
        let Some(end) = after.iter().position(|&b| b == b'"' || b == b'\n') else {
            break;
        };
        if !is_dynamic
            && after.get(end) == Some(&b'"')
            && let Some(raw) = after.get(..end)
            && raw.ends_with(b".js")
            && !raw.contains(&b'/')
            && let Ok(name) = std::str::from_utf8(raw)
        {
            imports.push(format!("static/js/{name}"));
        }
        cursor = name_start.saturating_add(end).saturating_add(1);
    }
    imports
}

/// `page` with `insert` in place of its bytes from `start` to `end`; `None`
/// when they are not in the page.
fn splice(page: &[u8], start: usize, end: usize, insert: &[u8]) -> Option<Vec<u8>> {
    let (head, tail) = (page.get(..start)?, page.get(end..)?);
    let mut body = Vec::with_capacity(
        head.len()
            .saturating_add(insert.len())
            .saturating_add(tail.len()),
    );
    body.extend_from_slice(head);
    body.extend_from_slice(insert);
    body.extend_from_slice(tail);
    Some(body)
}

const HEAD_END: &[u8] = b"</head>";
const TITLE_START: &[u8] = b"<title>";
const TITLE_END: &[u8] = b"</title>";
/// Where Blitnoï's own files go among the bundle's (policy, A-10).
const BLITNOI_PREFIX: &str = "_blitnoi/";
const HEAD_START: &[u8] = b"<head>";

/// Reloads the page when one of its script chunks fails to load.
///
/// The page loads about ninety chunks at once on a first visit; a proxy with a small
/// request queue (the Scalingo router keeps 50 requests per container) or a
/// rate limit answers part of them with 503, and a single missing chunk
/// leaves the page blank: the entry module, or a chunk it imports, never
/// runs, and nothing in the app can retry it. On reload the chunks already
/// received come from the browser's cache, so the burst is smaller. Chunks
/// imported later go through Vite's preload helper, which fires
/// `vite:preloadError`.
///
/// At any time: a module that failed to load cannot be imported again in the
/// page, as the browser keeps the failure of the module and of its imports,
/// so an element whose chunk a proxy refused after the page started stays
/// broken until a reload; and a reload resumes the same session. At most
/// three reloads a minute, after a random delay so that browsers failing
/// together do not come back together. If the attempt counter cannot be read
/// or saved, do not retry: its limit could be lost.
pub const RELOAD_ON_CHUNK_ERROR: &str = "<script>\
(function(){var k=\"blitnoi-chunk-reloads\",w=6e4,m=3,p=!1;\
function r(){if(p)return!0;var n=Date.now(),t=[];\
try{t=JSON.parse(sessionStorage.getItem(k)||\"[]\").filter(function(x){return n-x<w})}catch(e){return!1}\
if(t.length>=m)return!1;t.push(n);\
try{sessionStorage.setItem(k,JSON.stringify(t))}catch(e){return!1}\
p=!0;setTimeout(function(){location.reload()},300+Math.random()*1200);return!0}\
addEventListener(\"vite:preloadError\",function(e){if(r())e.preventDefault()});\
addEventListener(\"error\",function(e){var t=e.target;\
if(t&&(t.tagName===\"SCRIPT\"&&t.type===\"module\"||t.tagName===\"LINK\"&&t.rel===\"stylesheet\"))r()},!0)})();\
</script>";

fn collect(root: &Path, dir: &Path, out: &mut Vec<(String, Bytes)>) -> io::Result<()> {
    for entry in fs::read_dir(dir)? {
        let path = entry?.path();
        if path.is_dir() {
            collect(root, &path, out)?;
        } else {
            let relative = path.strip_prefix(root).map_err(io::Error::other)?;
            let key = relative
                .components()
                .map(|c| c.as_os_str().to_string_lossy())
                .collect::<Vec<_>>()
                .join("/");
            out.push((key, Bytes::from(fs::read(&path)?)));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Streamlit 1.68 (#17767): the frontend's folder, named with a leading
    /// `//`, gives its files under their own names.
    #[test]
    fn a_folder_named_with_two_slashes_loads_its_files() {
        let dir = std::env::temp_dir().join(format!("blitnoi-assets-{}", std::process::id()));
        fs::create_dir_all(dir.join("static")).unwrap();
        fs::write(dir.join(INDEX), "<html></html>").unwrap();
        fs::write(dir.join("static").join("app.js"), "x").unwrap();
        let doubled = std::path::PathBuf::from(format!("/{}", dir.display()));

        let loaded = Assets::load(&doubled);
        fs::remove_dir_all(&dir).unwrap();

        let assets = loaded.unwrap();
        assert!(assets.get(INDEX).is_some());
        assert!(assets.get("static/app.js").is_some());
    }

    fn langs(available: &[&str], query_param: &str) -> PageLangs {
        PageLangs {
            available: available.iter().map(|tag| (*tag).to_owned()).collect(),
            default: "en".to_owned(),
            query_param: query_param.to_owned(),
            set_dir: false,
        }
    }

    #[test]
    fn a_locale_s_direction_is_its_script_s() {
        for tag in [
            "ar", "he", "fa", "ur", "ps", "yi", "ckb", "dv", "ug", "ar-EG",
        ] {
            assert!(is_right_to_left(tag), "{tag}");
        }
        for tag in ["ar-Latn", "fr", "en", "ja", "zh-Hant-TW", "%%"] {
            assert!(!is_right_to_left(tag), "{tag}");
        }
    }

    #[test]
    fn tags_take_their_canonical_case() {
        assert_eq!(normalize_tag("pt_br").as_deref(), Some("pt-BR"));
        assert_eq!(normalize_tag("ZH-hant-tw").as_deref(), Some("zh-Hant-TW"));
        assert_eq!(normalize_tag("es-419").as_deref(), Some("es-419"));
        assert_eq!(normalize_tag("x y"), None);
        assert_eq!(normalize_tag("%%"), None);
        for (tag, expected) in [
            ("  EN_us_x_PRIVATE  ", "en-US-x-private"),
            ("sl_ROZAJ_biske", "sl-rozaj-biske"),
            ("en-AB12", "en-ab12"),
            ("en-123", "en-123"),
        ] {
            assert_eq!(normalize_tag(tag).as_deref(), Some(expected));
        }
        for tag in ["abcd", "en--US", "en-", "éé", "en-é", "en-123456789"] {
            assert_eq!(normalize_tag(tag), None, "{tag}");
        }
    }

    #[test]
    fn a_page_s_language_is_negotiated() {
        let app = langs(&["en", "fr", "ja"], "lang");
        assert_eq!(app.choose(None, Some("ja")), "ja");
        assert_eq!(app.choose(None, Some("fr-CA,fr;q=0.9")), "fr-CA");
        assert_eq!(app.choose(None, Some("de, ja;q=0.5, fr;q=0.8")), "fr");
        assert_eq!(app.choose(None, Some("de")), "en");
        assert_eq!(app.choose(Some("lang=ja"), Some("fr")), "ja");
        assert_eq!(app.choose(Some("lang=zz"), Some("fr")), "fr");
        assert_eq!(app.choose(Some("lang=%25%25"), None), "en");
        // Without catalogs, the browser's language as it is.
        assert_eq!(langs(&["en"], "").choose(None, Some("de-AT")), "de-AT");
    }

    #[test]
    fn language_selection_preserves_weights_ties_and_invalid_fallbacks() {
        let app = langs(&["en", "fr", "ja", "zh-Hant"], "lang");
        for (header, expected) in [
            ("fr;q=0.8,ja;q=0.8", "fr"),
            ("ja;q=0.8,fr;q=0.8", "ja"),
            (
                "de;q=1,fr;q=0.4,ja;q=0.5,fr-CA;q=0.6,zh-Hant-TW;q=0.8",
                "zh-Hant-TW",
            ),
            ("fr;q=0.9,ja;q=1,de;q=2", "ja"),
            ("fr;q=NaN,ja;q=0.5", "ja"),
            ("fr;q=inf,ja;q=inf", "fr"),
            ("fr;q=-0,ja;q=0.1", "ja"),
            ("fr;q=bogus,ja", "ja"),
            ("fr-CA;q=1,ja;q=2", "ja"),
            ("FR_ca,ja;q=0.8", "fr-CA"),
            ("fr;q=0.4,%%%%;q=1,ja;q=0.8", "ja"),
            ("*,de;q=0.9,fr;q=0.8", "fr"),
            ("fr;q=0,ja;q=-1", "en"),
        ] {
            assert_eq!(app.choose(None, Some(header)), expected, "{header}");
        }
        assert_eq!(app.choose(Some("lang=FR_ca"), Some("ja")), "fr-CA");
        assert_eq!(app.choose(Some("lang=de"), Some("ja")), "ja");
        assert_eq!(
            langs(&["en"], "").choose(None, Some("de-AT;q=0.4,ja;q=0.8")),
            "ja"
        );
    }
    use std::io::Read as _;

    fn script() -> Asset {
        let body = "console.log('blitnoi');\n".repeat(200);
        Asset::new("static/js/index.js", Bytes::from(body))
    }

    #[test]
    fn accept_encoding_is_read_with_its_weights() {
        assert!(accepts("gzip, deflate, br, zstd", "br"));
        assert!(accepts("gzip;q=0.5, br;q=1.0", "gzip"));
        assert!(!accepts("gzip, br;q=0", "br"));
        assert!(accepts("*", "br"));
        assert!(!accepts("*;q=0", "gzip"));
        assert!(!accepts("br;q=0, *", "br"));
        assert!(!accepts("identity", "gzip"));
        assert!(accepts("GZIP", "gzip"));
    }

    #[test]
    fn text_goes_as_it_is_until_compressed() {
        let asset = script();

        let before = asset.representation(Some("br, gzip"));
        assert_eq!(before.encoding, None);
        assert_eq!(before.body, asset.body());
        assert!(asset.wants_compressing(Some("br, gzip")));

        asset.compress();

        assert!(!asset.wants_compressing(Some("br, gzip")));
        let brotli = asset.representation(Some("gzip, deflate, br"));
        assert_eq!(brotli.encoding, Some(Encoding::Brotli));
        assert!(brotli.body.len().saturating_mul(4) < asset.len);
        let mut decoded = Vec::new();
        brotli::Decompressor::new(&*brotli.body, 4096)
            .read_to_end(&mut decoded)
            .unwrap();
        assert_eq!(decoded, asset.body());

        let gzip = asset.representation(Some("gzip"));
        assert_eq!(gzip.encoding, Some(Encoding::Gzip));
        let mut unzipped = Vec::new();
        flate2::read::GzDecoder::new(&*gzip.body)
            .read_to_end(&mut unzipped)
            .unwrap();
        assert_eq!(unzipped, asset.body());

        assert_eq!(asset.representation(None).encoding, None);
        assert_eq!(asset.representation(Some("identity")).encoding, None);
    }

    #[test]
    fn a_file_named_after_its_content_is_kept_compressed_only() {
        let text = "export const a = 1; ".repeat(400);
        let assets = Assets::from_files([
            (
                INDEX.to_owned(),
                Bytes::from(format!("<html>{text}</html>")),
            ),
            (
                "static/js/index.abc123.js".to_owned(),
                Bytes::from(text.clone()),
            ),
        ]);
        let (page, script) = (
            assets.get(INDEX).unwrap(),
            assets.get("static/js/index.abc123.js").unwrap(),
        );
        let identity = script.etag.clone();
        page.compress();
        script.compress();

        // The page is read to build its variants, and stays; the script goes.
        assert!(page.holds_body());
        assert!(!script.holds_body());
        assert_eq!(
            script.representation(Some("br")).encoding,
            Some(Encoding::Brotli)
        );
        assert!(!script.holds_body());

        // A request without an encoding gets the file as it was, under the
        // same entity tag, and the file is kept from then on.
        let plain = script.representation(None);
        assert_eq!(plain.encoding, None);
        assert_eq!(plain.body, text);
        assert_eq!(plain.etag, &identity);
        assert!(script.holds_body());
    }

    #[test]
    fn html_goes_at_the_end_of_the_head_of_the_page() {
        let page = "<html><head><title>app</title></head><body></body></html>";
        let assets = Assets::from_files([
            (INDEX.to_owned(), Bytes::from_static(page.as_bytes())),
            ("app.js".to_owned(), Bytes::from_static(b"let a;")),
        ]);
        let before = assets.get(INDEX).unwrap().etag.clone();

        let assets = assets.with_head_html("<style>a{}</style>");

        let index = assets.get(INDEX).unwrap();
        assert_eq!(
            index.body(),
            "<html><head><title>app</title><style>a{}</style></head><body></body></html>"
        );
        assert_ne!(index.etag, before);
        assert_eq!(assets.get("app.js").unwrap().body(), "let a;");
    }

    #[test]
    fn the_title_replaces_the_page_s_own() {
        let assets = Assets::from_files([(
            INDEX.to_owned(),
            Bytes::from_static(b"<html><head><title>Blitno\xc3\xaf</title></head></html>"),
        )])
        .with_title("Sales &amp; margins");

        assert_eq!(
            &*assets.get(INDEX).unwrap().body(),
            b"<html><head><title>Sales &amp; margins</title></head></html>"
        );
        let untitled = Assets::from_files([(INDEX.to_owned(), Bytes::from_static(b"<html/>"))])
            .with_title("Sales");
        assert_eq!(&*untitled.get(INDEX).unwrap().body(), b"<html/>");
    }

    #[test]
    fn html_goes_at_the_start_of_the_head_before_the_scripts() {
        let page = "<html><head><script type=\"module\" src=\"a.js\"></script></head></html>";
        let assets = Assets::from_files([(INDEX.to_owned(), Bytes::from_static(page.as_bytes()))]);
        let before = assets.get(INDEX).unwrap().etag.clone();

        let assets = assets.with_head_start_html("<script>x()</script>");

        let index = assets.get(INDEX).unwrap();
        assert_eq!(
            index.body(),
            "<html><head><script>x()</script><script type=\"module\" src=\"a.js\"></script></head></html>"
        );
        assert_ne!(index.etag, before);
    }

    #[test]
    fn a_page_without_head_tag_gets_the_html_at_the_end_of_its_head() {
        let page = "<html><head lang=\"fr\"><title>app</title></head></html>";
        let assets = Assets::from_files([(INDEX.to_owned(), Bytes::from_static(page.as_bytes()))])
            .with_head_start_html("<script>x()</script>");
        assert_eq!(
            assets.get(INDEX).unwrap().body(),
            "<html><head lang=\"fr\"><title>app</title><script>x()</script></head></html>"
        );
    }

    #[test]
    fn the_reload_script_is_bounded_and_reloads_at_any_time() {
        let script = RELOAD_ON_CHUNK_ERROR;
        assert!(script.starts_with("<script>") && script.ends_with("</script>"));
        assert_eq!(script.matches("</script>").count(), 1);
        assert!(script.contains("vite:preloadError"));
        assert!(script.contains("t.type===\"module\""));
        assert!(script.contains(",!0)"), "the error listener captures");
        // still bounded, by the same counter
        assert!(script.contains("m=3") && script.contains("w=6e4"));
        assert!(script.contains("\"blitnoi-chunk-reloads\""));
        // a reload resumes the session: no guard on clicks, keys or time
        assert!(!script.contains("pointerdown") && !script.contains("keydown"));
        assert!(!script.contains("performance.now()"));
    }

    #[test]
    fn each_encoding_has_its_own_etag() {
        let asset = script();
        asset.compress();

        let plain = asset.representation(None).etag.clone();
        let brotli = asset.representation(Some("br")).etag.clone();
        let gzip = asset.representation(Some("gzip")).etag.clone();

        assert_ne!(plain, brotli);
        assert_ne!(brotli, gzip);
        for etag in [plain, brotli, gzip] {
            assert!(asset.has_etag(etag.as_bytes()));
        }
    }

    #[test]
    #[cfg_attr(
        miri,
        ignore = "starts the process's compression thread, which never ends, and Miri wants every thread ended"
    )]
    fn the_page_and_its_files_are_compressed_first() {
        let script = |text: &str| Bytes::from(text.repeat(2048));
        let page = "<html><head>\
            <script src=\"./static/js/b.js\"></script>\
            <link rel=\"modulepreload\" href=\"./static/js/a.js\">\
            </head></html>";
        let assets = Assets::from_files([
            ("static/js/a.js".to_owned(), script("a")),
            ("static/js/b.js".to_owned(), script("b")),
            ("static/js/lazy.js".to_owned(), script("lazy")),
            ("static/js/chart.js".to_owned(), script("chart")),
            ("static/media/logo.png".to_owned(), script("png")),
            (INDEX.to_owned(), Bytes::from(page.repeat(20))),
        ]);
        let order: Vec<_> = assets
            .in_compression_order()
            .into_iter()
            .map(|(path, _)| path)
            .collect();
        assert_eq!(
            order,
            [
                INDEX,
                "static/js/b.js",
                "static/js/a.js",
                "static/js/chart.js",
                "static/js/lazy.js",
            ]
        );

        assets.compress_in_background();
        let lazy = assets.get("static/js/lazy.js").unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        while lazy.representation(Some("br")).encoding.is_none() {
            assert!(std::time::Instant::now() < deadline, "never compressed");
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
        assert!(!lazy.wants_compressing(Some("br, gzip")));
    }

    #[test]
    fn small_and_binary_files_are_not_compressed() {
        let small = Asset::new("index.js", Bytes::from_static(b"console.log(1)"));
        let image = Asset::new("logo.png", Bytes::from(vec![0_u8; 4096]));

        assert!(!small.compressible);
        assert!(!image.compressible);
        assert!(!image.wants_compressing(Some("br")));
    }
}
