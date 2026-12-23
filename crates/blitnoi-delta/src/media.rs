// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Media identities shared by the server and browser runtimes.

use crate::to_u64;

/// Hash the complete immutable bytes and serving metadata.
///
/// Length framing and
/// the optional-name tag distinguish concatenations and inline/attachment use.
/// Session identity and sampled keys never participate: a hash grants no access.
#[must_use]
pub fn media_content_id(content: &[u8], mimetype: &str, download_name: Option<&str>) -> String {
    let mut hash = media_content_hasher(to_u64(content.len()), mimetype, download_name);
    hash.update(content);
    hash.finalize().to_hex().to_string()
}

/// Start a media hash for exactly `size` bytes, to be fed incrementally by a
/// snapshot writer. The caller must reject short or overlong input.
#[must_use]
pub fn media_content_hasher(
    size: u64,
    mimetype: &str,
    download_name: Option<&str>,
) -> blake3::Hasher {
    let mut hash = blake3::Hasher::new();
    hash.update(b"blitnoi-media-v1\0");
    hash.update(&[u8::from(download_name.is_some())]);
    for part in [mimetype.as_bytes(), download_name.unwrap_or("").as_bytes()] {
        hash.update(&to_u64(part.len()).to_le_bytes());
        hash.update(part);
    }
    hash.update(&size.to_le_bytes());
    hash
}

#[cfg(test)]
mod tests {
    use super::media_content_id;

    #[test]
    fn shared_ids_preserve_the_server_v1_format() {
        assert_eq!(
            media_content_id(b"", "application/octet-stream", None),
            "7647bb6b24a8f37e4618ab5b20ea1faf777111f4b47e9e52c6ed4cf40c08cf77"
        );
        assert_eq!(
            media_content_id(b"report", "text/plain", Some("report.txt")),
            "2a4d22e946a45b3177536045c885303767897e9bbe8e9269c395e71e2df5acb1"
        );
    }
}
