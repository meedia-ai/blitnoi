// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Streamlit wire protocol for Blitnoï.
//!
//! Rust types for the Streamlit protobuf messages (`ForwardMsg`, `BackMsg` and
//! the element definitions) exchanged with the frontend, generated at build
//! time by prost.
//!
//! Messages declared without a package (most of them) are at the crate root;
//! the `streamlit` and `openmetrics` packages are submodules.
//!
//! The `.proto` sources are vendored unmodified in `proto/streamlit/proto`;
//! `proto/SOURCE` records the Streamlit release they come from. Update them
//! with `scripts/sync-streamlit-proto.sh <streamlit-tag>`.
//!
//! Blitnoï's own fields, for its patched frontend, are declared in
//! `proto/blitnoi` and added to the messages they mirror, as `blitnoi_*`
//! fields numbered from 1000 (`proto/blitnoi/FIELDS.md`).

/// The Streamlit release the protocol comes from, read from `proto/SOURCE`.
/// The frontend bundle is pinned to the same release.
pub const STREAMLIT_VERSION: &str = include!(concat!(env!("OUT_DIR"), "/streamlit_version.rs"));

mod generated {
    #![allow(
        clippy::all,
        clippy::pedantic,
        clippy::nursery,
        clippy::restriction,
        rustdoc::all,
        reason = "generated code and doc comments copied from upstream .proto files"
    )]
    include!(concat!(env!("OUT_DIR"), "/streamlit_proto.rs"));
}

pub use generated::*;

#[cfg(test)]
mod tests {
    use super::*;
    use prost::Message as _;

    #[test]
    fn blitnoi_fields_end_the_encoding_when_set() {
        let stock = TextInput {
            id: "i".into(),
            label: "l".into(),
            ..Default::default()
        };
        let encoded = |text: Option<&str>| {
            TextInput {
                blitnoi_validation_error: text.map(Into::into),
                ..stock.clone()
            }
            .encode_to_vec()
        };

        assert_eq!(encoded(None), stock.encode_to_vec());
        // Field 1005, a string: tag 8042, as a varint.
        let mut invalid = stock.encode_to_vec();
        invalid.extend([0xea, 0x3e, 1, b'A']);
        assert_eq!(encoded(Some("A")), invalid);
        let mut empty = stock.encode_to_vec();
        empty.extend([0xea, 0x3e, 0]);
        assert_eq!(encoded(Some("")), empty);
    }

    #[test]
    fn forward_msg_round_trips() {
        let msg = ForwardMsg {
            hash: "abc".into(),
            r#type: Some(forward_msg::Type::ScriptFinished(
                forward_msg::ScriptFinishedStatus::FinishedSuccessfully.into(),
            )),
            ..Default::default()
        };

        let decoded = ForwardMsg::decode(msg.encode_to_vec().as_slice()).unwrap();

        assert_eq!(decoded, msg);
    }
}
