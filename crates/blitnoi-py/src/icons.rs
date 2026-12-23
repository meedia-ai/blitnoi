// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The emoji and Material icon names Streamlit accepts as icons.
//!
//! The names come from Streamlit through `scripts/sync-streamlit-icons.py`,
//! sorted, one per line. They live in the binary, which spares the Python
//! package a large module to import.

use std::sync::LazyLock;

use pyo3::prelude::*;

static EMOJIS: LazyLock<Vec<&str>> =
    LazyLock::new(|| include_str!("../data/emojis.txt").lines().collect());
static MATERIAL_ICONS: LazyLock<Vec<&str>> =
    LazyLock::new(|| include_str!("../data/material_icons.txt").lines().collect());
/// The longest emoji, in bytes: no prefix longer than it is one.
static LONGEST_EMOJI: LazyLock<usize> =
    LazyLock::new(|| EMOJIS.iter().map(|emoji| emoji.len()).max().unwrap_or(0));

/// Whether `text` is an emoji Streamlit knows, with or without the emoji
/// variation selector, which Streamlit ignores.
#[pyfunction]
fn is_emoji(text: &str) -> bool {
    let text = text.replace('\u{fe0f}', "");
    EMOJIS.binary_search(&text.as_str()).is_ok()
}

/// The longest emoji Streamlit knows that `text` starts with, or "", as
/// Streamlit finds icons at the start of option labels.
#[pyfunction]
fn leading_emoji(text: &str) -> String {
    let longest = *LONGEST_EMOJI;
    let ends = text
        .char_indices()
        .skip(1)
        .map(|(end, _)| end)
        .chain([text.len()])
        .take_while(|&end| end <= longest);
    ends.filter_map(|end| text.get(..end))
        .filter(|prefix| EMOJIS.binary_search(prefix).is_ok())
        .last()
        .unwrap_or("")
        .to_owned()
}

/// Whether `name` is a Material icon, as in `:material/name:`.
#[pyfunction]
fn is_material_icon(name: &str) -> bool {
    MATERIAL_ICONS.binary_search(&name).is_ok()
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(is_emoji, m)?)?;
    m.add_function(wrap_pyfunction!(is_material_icon, m)?)?;
    m.add_function(wrap_pyfunction!(leading_emoji, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_sorted_for_binary_search() {
        assert!(EMOJIS.is_sorted() && MATERIAL_ICONS.is_sorted());
        assert!(EMOJIS.len() > 1000 && MATERIAL_ICONS.len() > 1000);
    }

    #[test]
    fn emojis_are_found_with_or_without_the_variation_selector() {
        assert!(is_emoji("🔥"));
        assert!(is_emoji("⚙\u{fe0f}"));
        assert!(!is_emoji("🔥🔥"));
        assert!(is_material_icon("thumb_up"));
        assert!(!is_material_icon("thumb_upp"));
    }

    #[test]
    fn the_longest_leading_emoji_is_found() {
        assert_eq!(leading_emoji("🔥 Hot"), "🔥");
        // A keycap is longer than the digit it starts with.
        assert_eq!(leading_emoji("1\u{fe0f}\u{20e3}x"), "1\u{fe0f}\u{20e3}");
        assert_eq!(leading_emoji("Hot 🔥"), "");
        assert_eq!(leading_emoji(""), "");
    }
}
