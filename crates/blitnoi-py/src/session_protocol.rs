// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! The same bounded reducer produces live, exported and browser-local pages.
use blitnoi_delta::{ContentStore, ReplicatedSession, default_limits};
use blitnoi_proto::{ForwardMsg, ForwardMsgList, NewSession, WidgetStates, forward_msg};
use prost::Message as _;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use std::sync::Arc;

/// Project normalized export messages to the session Snapshot schema. All
/// content is inline for offline use; assets have already been packaged by the
/// export layer. No commands, outcomes, credentials or effects leave this call.
#[pyfunction]
#[pyo3(signature = (messages, widgets=None))]
#[expect(
    clippy::map_err_ignore,
    reason = "the codes are the errors an export reports, with no detail of the input"
)]
pub(crate) fn render_snapshot<'py>(
    py: Python<'py>,
    messages: &[u8],
    widgets: Option<&[u8]>,
) -> PyResult<Bound<'py, PyBytes>> {
    let limits = default_limits();
    let too_large =
        |bytes: &[u8]| u64::try_from(bytes.len()).unwrap_or(u64::MAX) > limits.snapshot_bytes;
    if too_large(messages) || widgets.is_some_and(too_large) {
        return Err(PyValueError::new_err("export_snapshot_too_large"));
    }
    let bytes = py
        .detach(|| -> Result<Vec<u8>, String> {
            let input = ForwardMsgList::decode(messages).map_err(|_| "invalid_export_messages")?;
            let mut limits = limits;
            limits.inline_bytes =
                u32::try_from(limits.snapshot_bytes).map_err(|_| "export_snapshot_too_large")?;
            let mut tree = ReplicatedSession::new(
                "export".into(),
                limits,
                Arc::new(ContentStore::new(
                    usize::try_from(limits.state_bytes).unwrap_or(usize::MAX),
                    usize::try_from(limits.max_nodes).unwrap_or(usize::MAX),
                )),
            )
            .map_err(|error| error.to_string())?;
            if !input.messages.first().is_some_and(|message| {
                matches!(message.r#type, Some(forward_msg::Type::NewSession(_)))
            }) {
                tree.ingest(
                    ForwardMsg {
                        metadata: Some(blitnoi_proto::ForwardMsgMetadata {
                            run: Some(blitnoi_proto::RunIdentity {
                                script_run_id: "export".into(),
                                ..Default::default()
                            }),
                            ..Default::default()
                        }),
                        r#type: Some(forward_msg::Type::NewSession(NewSession::default())),
                        ..Default::default()
                    },
                    0,
                )
                .map_err(|error| error.to_string())?;
            }
            for (index, mut message) in input.messages.into_iter().enumerate() {
                if matches!(message.r#type, Some(forward_msg::Type::NewSession(_))) {
                    message.metadata.get_or_insert_default().run =
                        Some(blitnoi_proto::RunIdentity {
                            script_run_id: format!("export-{index}"),
                            ..Default::default()
                        });
                }
                tree.ingest(message, 0).map_err(|error| error.to_string())?;
                // Export never executes effects. Reclaim them as messages are
                // reduced so an app with many transient effects can still export.
                if let Some(last) = tree
                    .effects(tree.handled_effect())
                    .map_err(|error| error.to_string())?
                    .last()
                {
                    tree.acknowledge_effects(last.seq)
                        .map_err(|error| error.to_string())?;
                }
            }
            if let Some(widgets) = widgets.filter(|bytes| !bytes.is_empty()) {
                let mut widgets =
                    WidgetStates::decode(widgets).map_err(|_| "invalid_export_widgets")?;
                // A sidebar or report projection can remove widgets. Do not
                // disclose their values in the exported page.
                let rendered: std::collections::BTreeSet<_> = tree
                    .snapshot()
                    .snapshot
                    .widgets
                    .unwrap_or_default()
                    .widgets
                    .into_iter()
                    .map(|widget| widget.id)
                    .collect();
                widgets
                    .widgets
                    .retain(|widget| rendered.contains(&widget.id));
                tree.set_widgets(widgets, 0)
                    .map_err(|error| error.to_string())?;
            }
            let snapshot = tree.export().snapshot;
            if u64::try_from(snapshot.encoded_len()).unwrap_or(u64::MAX) > limits.snapshot_bytes {
                return Err("export_snapshot_too_large".into());
            }
            Ok(snapshot.encode_to_vec())
        })
        .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &bytes))
}
