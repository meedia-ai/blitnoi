// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Hashes Streamlit computes in Python over text of its own making, done
//! here without making the text.

#[cfg(feature = "server")]
use std::sync::LazyLock;

use blake2::digest::consts::U16;
use blake2::{Blake2b, Digest as _};
#[cfg(feature = "server")]
use blitnoi_server::remembered::{ByDigest, DigestBuilder};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

/// The names of datasets seen lately, by a 256-bit content digest: a chart
/// mostly shows the same data from one rerun to the next, as several charts of
/// a run often do, without retaining multi-megabyte copies of each payload.
#[cfg(feature = "server")]
static NAMES: LazyLock<ByDigest<String>> = LazyLock::new(|| ByDigest::new(MAX_REMEMBERED_HASHES));
#[cfg(feature = "server")]
const MAX_REMEMBERED_HASHES: usize = 1024;

#[cfg(feature = "server")]
static IDENTITIES: LazyLock<ByDigest<String>> =
    LazyLock::new(|| ByDigest::new(MAX_REMEMBERED_HASHES));

/// The name of a chart's dataset: Streamlit's `calc_hash(data_bytes)`, the
/// hash of the Arrow bytes themselves since 1.67 (before, of their `str`);
/// remembered for the same bytes.
#[pyfunction]
fn dataset_name(py: Python<'_>, data: &[u8]) -> String {
    py.detach(|| remembered_dataset_name(data))
}

/// The same media identity in native and Pyodide sessions, without copying bytes.
#[pyfunction]
#[pyo3(signature = (data, mimetype, download_name=None))]
fn media_content_id(
    py: Python<'_>,
    data: &[u8],
    mimetype: &str,
    download_name: Option<&str>,
) -> String {
    py.detach(|| blitnoi_delta::media_content_id(data, mimetype, download_name))
}

#[cfg(feature = "server")]
fn remembered_dataset_name(data: &[u8]) -> String {
    NAMES.get_or_compute(data, content_hash)
}

/// The browser build serves one page: nothing to remember between runs.
#[cfg(not(feature = "server"))]
fn remembered_dataset_name(data: &[u8]) -> String {
    content_hash(data)
}

/// Streamlit's `calc_hash` of bytes: `BLAKE2b`, 16 bytes, in hex.
fn content_hash(data: &[u8]) -> String {
    hex(&Blake2b::<U16>::digest(data))
}

const REPR_SINGLE: [([u8; 4], u8); 256] = build_repr_table(b'\'');
const REPR_DOUBLE: [([u8; 4], u8); 256] = build_repr_table(b'"');

#[expect(
    clippy::indexing_slicing,
    clippy::as_conversions,
    reason = "every u8 index 0..=255 and nibble 0..16 fits usize and is in bounds"
)]
const fn build_repr_table(quote: u8) -> [([u8; 4], u8); 256] {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut table = [([0_u8; 4], 0_u8); 256];
    let mut byte = 0_u8;
    loop {
        table[byte as usize] = match byte {
            b'\\' => (*b"\\\\\0\0", 2),
            b'\t' => (*b"\\t\0\0", 2),
            b'\n' => (*b"\\n\0\0", 2),
            b'\r' => (*b"\\r\0\0", 2),
            _ if byte == quote => ([b'\\', quote, 0, 0], 2),
            0x20..=0x7e => ([byte, 0, 0, 0], 1),
            _ => (
                [
                    b'\\',
                    b'x',
                    HEX[(byte >> 4) as usize],
                    HEX[(byte & 15) as usize],
                ],
                4,
            ),
        };
        if byte == u8::MAX {
            break;
        }
        byte = byte.saturating_add(1);
    }
    table
}

/// Feeds the hasher what `repr(bytes)` would be, without building it: a
/// prefix, the bytes as printable ASCII or escapes, and a closing quote.
#[expect(
    clippy::indexing_slicing,
    reason = "2048 bytes expand to at most 8192 bytes, leaving 4 bytes of write room in 8196"
)]
fn update_bytes_repr(hasher: &mut Blake2b<U16>, data: &[u8]) {
    // Python quotes with `'`, unless the bytes hold a `'` and no `"`.
    let single = !data.contains(&b'\'') || data.contains(&b'"');
    let (quote, table) = if single {
        (b'\'', &REPR_SINGLE)
    } else {
        (b'"', &REPR_DOUBLE)
    };
    hasher.update([b'b', quote]);
    let mut buf = [0_u8; 8196];
    for chunk in data.chunks(2048) {
        let mut pos = 0_usize;
        for &byte in chunk {
            let (seq, len) = table[usize::from(byte)];
            buf[pos..pos.saturating_add(4)].copy_from_slice(&seq);
            pos = pos.saturating_add(usize::from(len));
        }
        hasher.update(&buf[..pos]);
    }
    hasher.update([quote]);
}

/// The hash in an element's ID, as Streamlit computes it: over the element's
/// type, its key if it has one, and the names and values of what tells it
/// apart, each as the text Python shows for it.
#[pyfunction]
#[pyo3(signature = (element_type, user_key, identity))]
#[expect(
    clippy::needless_pass_by_value,
    reason = "PyO3 extracts a list as a `Vec`, not a slice"
)]
fn element_id_hash(
    py: Python<'_>,
    element_type: &str,
    user_key: Option<&str>,
    identity: Vec<(String, Bound<'_, PyAny>)>,
) -> PyResult<String> {
    // Borrow immutable Python bytes; never build their much larger repr.
    let parts = identity
        .iter()
        .map(|(name, value)| {
            if let Ok(value) = value.cast::<PyBytes>() {
                Ok((name.as_str(), value.as_bytes(), true))
            } else {
                Ok((
                    name.as_str(),
                    value.cast::<PyString>()?.to_str()?.as_bytes(),
                    false,
                ))
            }
        })
        .collect::<PyResult<Vec<_>>>()?;
    let large = parts
        .iter()
        .any(|(_, value, binary)| *binary && value.len() >= 8192);
    let hash = || {
        let compute = || identity_hash(element_type, user_key, &parts);
        #[cfg(feature = "server")]
        if large {
            // Length-prefixed fields and type tags make the digest unambiguous
            // without allocating a multi-megabyte buffer for the combined key.
            let mut digest = DigestBuilder::new();
            digest.update_framed(element_type.as_bytes());
            digest.update_framed(user_key.unwrap_or_default().as_bytes());
            for (name, value, binary) in &parts {
                digest.update(&[u8::from(*binary)]);
                digest.update_framed(name.as_bytes());
                digest.update_framed(value);
            }
            return IDENTITIES.get_or_compute_key(digest.finish(), compute);
        }
        compute()
    };
    Ok(if large { py.detach(hash) } else { hash() })
}

fn identity_hash(
    element_type: &str,
    user_key: Option<&str>,
    identity: &[(&str, &[u8], bool)],
) -> String {
    let mut hasher = Blake2b::<U16>::new();
    hasher.update(element_type.as_bytes());
    if let Some(key) = user_key.filter(|key| !key.is_empty()) {
        hasher.update(key.as_bytes());
    }
    for (name, value, binary) in identity {
        hasher.update(name.as_bytes());
        if *binary {
            update_bytes_repr(&mut hasher, value);
        } else {
            hasher.update(value);
        }
    }
    hex(&hasher.finalize())
}

/// The lowercase hexadecimal digit of `nibble`, below 16.
#[inline]
#[expect(clippy::indexing_slicing, reason = "callers pass a nibble, below 16")]
fn hex_digit(nibble: u8) -> u8 {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    HEX[usize::from(nibble)]
}

fn hex(digest: &[u8]) -> String {
    let mut text = String::with_capacity(digest.len().saturating_mul(2));
    for &byte in digest {
        text.push(char::from(hex_digit(byte >> 4)));
        text.push(char::from(hex_digit(byte & 15)));
    }
    text
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_content_id, m)?)?;
    m.add_function(wrap_pyfunction!(dataset_name, m)?)?;
    m.add_function(wrap_pyfunction!(element_id_hash, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    // streamlit.util.calc_hash(data): hashlib.blake2b(data, digest_size=16)
    const STREAMLIT_NAMES: [(&[u8], &str); 3] = [
        (b"", "cae66941d9efbd404e4d88758ea67670"),
        (b"it's", "27b305499ef2d760ba44acc01bcb8346"),
        (
            b"a'b\"c\\\x00\xff\n\t\r~ \x7f",
            "4a6dd667f81c38e3052e0d597518b7a7",
        ),
    ];

    fn every_byte() -> Vec<u8> {
        (0..=255_u8).cycle().take(256 * 20).collect()
    }

    #[test]
    fn datasets_are_named_as_streamlit_names_them() {
        for (data, name) in STREAMLIT_NAMES {
            assert_eq!(content_hash(data), name);
        }
        // Longer than the chunks the text is hashed in.
        assert_eq!(
            content_hash(&every_byte()),
            "92cec7265a4a9a281747b9ce8932ef6e"
        );
    }

    #[test]
    fn remembered_names_are_those_streamlit_gives() {
        for _ in 0..2 {
            for (data, name) in STREAMLIT_NAMES {
                assert_eq!(remembered_dataset_name(data), name);
            }
            assert_eq!(
                remembered_dataset_name(&every_byte()),
                "92cec7265a4a9a281747b9ce8932ef6e"
            );
        }
    }

    #[cfg(feature = "server")]
    #[test]
    fn remembered_names_are_bounded() {
        for number in 0..MAX_REMEMBERED_HASHES + 10 {
            let data = format!("dataset {number}");
            assert_eq!(
                remembered_dataset_name(data.as_bytes()),
                content_hash(data.as_bytes())
            );
        }
        assert!(NAMES.len() <= MAX_REMEMBERED_HASHES);
    }

    #[test]
    fn bytes_repr_hashing_matches_python_quoting_rules() {
        assert_eq!(
            identity_hash("chart", None, &[("data", b"it's", true)]),
            identity_hash("chart", None, &[("data", b"b\"it's\"", false)]),
        );
        assert_eq!(
            identity_hash("chart", None, &[("data", b"a'b\"c\\\x00\xff\n\t\r", true)]),
            identity_hash(
                "chart",
                None,
                &[("data", b"b'a\\'b\"c\\\\\\x00\\xff\\n\\t\\r'", false)],
            ),
        );
    }
}
