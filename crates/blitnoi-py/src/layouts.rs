// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Native layout blocks, which hold other elements: `st.container`, the rows
//! and columns of `st.columns`, `st.grid` and its cells, `st.card`,
//! `st.expander`, `st.tabs` and `st.popover`.
//!
//! The Python layer checks arguments with Streamlit's rules and resolves
//! keywords such as alignments to their protobuf numbers.

use blitnoi_proto::block::ChatMessage;
use blitnoi_proto::block::{
    Card, Column, Dialog, Expandable, FlexContainer, GridCell, GridContainer, Loading, Popover,
    Tab, TabContainer, Transparent,
};
use blitnoi_proto::streamlit::GapConfig;
use blitnoi_proto::streamlit::HeightConfig;
use blitnoi_proto::streamlit::gap_config::GapSpec;
use blitnoi_proto::streamlit::height_config::HeightSpec;
use blitnoi_proto::{Block, block};
use pyo3::prelude::*;

use crate::delta::Delta;
use crate::elements::{Size, height_config, width_config};

/// A gap between elements: a `GapSize` number, or pixels.
pub(crate) const fn gap_config(gap_size: Option<i32>, pixel_gap: Option<u32>) -> Option<GapConfig> {
    let spec = match (gap_size, pixel_gap) {
        (_, Some(pixels)) => GapSpec::PixelGap(pixels),
        (Some(size), None) => GapSpec::GapSize(size),
        (None, None) => return None,
    };
    Some(GapConfig {
        gap_spec: Some(spec),
    })
}

/// A block that lays out its elements in a row or a column. With `loading`,
/// it is a loading block (`Block.loading`), whose skeleton is
/// `skeleton_height` tall, or of the frontend's default height when unset;
/// `skeleton_height` is ignored without `loading`.
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    *, direction, wrap, border, gap_size, pixel_gap, scale, justify, align, allow_empty,
    width, height, id, autoscroll, grid_cell = None, loading = false, skeleton_height = None
))]
fn flex_container(
    direction: i32,
    wrap: bool,
    border: bool,
    gap_size: Option<i32>,
    pixel_gap: Option<u32>,
    scale: f32,
    justify: i32,
    align: i32,
    allow_empty: bool,
    width: Option<Size>,
    height: Option<Size>,
    id: Option<String>,
    autoscroll: Option<bool>,
    grid_cell: Option<(u32, u32, bool)>,
    loading: bool,
    skeleton_height: Option<Size>,
) -> Delta {
    Delta::block(Block {
        blitnoi_form_focus: None,
        // A cell of an `st.grid`: its column span, row span, and whether it
        // takes the whole row.
        grid_cell: grid_cell.map(|(column_span, row_span, column_span_all)| GridCell {
            column_span,
            row_span,
            column_span_all,
        }),
        r#type: Some(block::Type::FlexContainer(FlexContainer {
            border,
            gap_config: gap_config(gap_size, pixel_gap),
            scale,
            direction,
            wrap,
            justify,
            align,
        })),
        allow_empty,
        id,
        width_config: width.map(width_config),
        height_config: height.map(height_config),
        autoscroll,
        blitnoi_form_clear: None,
        loading: loading.then(|| Loading {
            skeleton_height: skeleton_height.map(height_config),
        }),
    })
}

/// An `st.grid`: `columns` and `min_column_width_px` are unset for "auto",
/// `vertical_alignment` is a `GridContainer.VerticalAlignment` number, and
/// `row_height` the pixels of every row, unset for rows as tall as their
/// content.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    *, columns, min_column_width_px, row_gap_size, row_pixel_gap, column_gap_size,
    column_pixel_gap, vertical_alignment, border, wrap, dense, row_height, width, height, id
))]
fn grid_container(
    columns: Option<u32>,
    min_column_width_px: Option<u32>,
    row_gap_size: Option<i32>,
    row_pixel_gap: Option<u32>,
    column_gap_size: Option<i32>,
    column_pixel_gap: Option<u32>,
    vertical_alignment: i32,
    border: bool,
    wrap: bool,
    dense: bool,
    row_height: Option<u32>,
    width: Size,
    height: Size,
    id: Option<String>,
) -> Delta {
    use blitnoi_proto::block::grid_container::RowHeightMode;
    Delta::block(Block {
        r#type: Some(block::Type::GridContainer(GridContainer {
            columns,
            min_column_width_px,
            row_gap_config: gap_config(row_gap_size, row_pixel_gap),
            column_gap_config: gap_config(column_gap_size, column_pixel_gap),
            vertical_alignment,
            border,
            row_height_mode: if row_height.is_some() {
                RowHeightMode::Fixed
            } else {
                RowHeightMode::Content
            }
            .into(),
            row_height_config: row_height.map(|pixels| HeightConfig {
                height_spec: Some(HeightSpec::PixelHeight(pixels)),
            }),
            dense,
            wrap: Some(wrap),
        })),
        allow_empty: true,
        id,
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        ..Default::default()
    })
}

/// The block of an `st.dialog`: `width` is a `Block.Dialog.DialogWidth`
/// number and `position` a `Block.Dialog.DialogPosition` one, `id` the
/// dialog's element ID, and `dialog_id` the same when dismissing the dialog
/// reruns the script.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    *, title, dismissible, width, icon, is_open, id, dialog_id, position = 0, pixel_width = None
))]
fn dialog(
    title: String,
    dismissible: bool,
    width: i32,
    icon: String,
    is_open: Option<bool>,
    id: String,
    dialog_id: String,
    position: i32,
    pixel_width: Option<u32>,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Dialog(Dialog {
            title,
            dismissible,
            width,
            is_open,
            id: dialog_id,
            icon,
            position,
            pixel_width,
        })),
        id: Some(id),
        ..Default::default()
    })
}

/// A column of `st.columns`, which takes `weight` of its row's width;
/// `show_divider` draws a line between it and the next column.
#[pyfunction]
#[pyo3(signature = (
    *, weight, gap_size, pixel_gap, vertical_alignment, show_border, show_divider = false
))]
fn column(
    weight: f64,
    gap_size: Option<i32>,
    pixel_gap: Option<u32>,
    vertical_alignment: i32,
    show_border: bool,
    show_divider: bool,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Column(Column {
            weight,
            vertical_alignment,
            show_border,
            gap_config: gap_config(gap_size, pixel_gap),
            show_divider,
        })),
        allow_empty: true,
        ..Default::default()
    })
}

/// A layout-transparent block, between a container made outside a fragment
/// and what the fragment writes into it.
#[pyfunction]
fn transparent_block() -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Transparent(Transparent {})),
        allow_empty: true,
        ..Default::default()
    })
}

/// The block of an `st.expander`. `id` is set for an expander that reports
/// whether it is open, like a widget; `block_id` for one with an ID at all.
/// An expander bound to the URL has its `query_param_key`, and its
/// `default_expanded` for the URL to omit.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    *, label, expanded, icon, id, expandable_type, block_id, width,
    query_param_key = None, default_expanded = None
))]
fn expandable(
    label: String,
    expanded: bool,
    icon: String,
    id: Option<String>,
    expandable_type: i32,
    block_id: Option<String>,
    width: Size,
    query_param_key: Option<String>,
    default_expanded: Option<bool>,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Expandable(Expandable {
            label,
            expanded: Some(expanded),
            icon,
            id,
            r#type: expandable_type,
            query_param_key,
            default_expanded,
            ..Default::default()
        })),
        allow_empty: true,
        id: block_id,
        width_config: Some(width_config(width)),
        ..Default::default()
    })
}

/// The block of an `st.status`: an expander with a `Block.Expandable.State`;
/// `expanded` None leaves the browser's choice as it is.
#[pyfunction]
#[pyo3(signature = (*, label, expanded, icon, expandable_type, state, width))]
fn status_block(
    label: String,
    expanded: Option<bool>,
    icon: String,
    expandable_type: i32,
    state: i32,
    width: Size,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Expandable(Expandable {
            label,
            expanded,
            icon,
            id: None,
            r#type: expandable_type,
            state,
            query_param_key: None,
            default_expanded: None,
        })),
        allow_empty: true,
        width_config: Some(width_config(width)),
        ..Default::default()
    })
}

/// The block of an `st.chat_message`; `avatar_type` is a
/// `Block.ChatMessage.AvatarType` number.
#[pyfunction]
#[pyo3(signature = (*, name, avatar, avatar_type, width))]
fn chat_message(name: String, avatar: String, avatar_type: i32, width: Size) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::ChatMessage(ChatMessage {
            name,
            avatar,
            avatar_type,
        })),
        allow_empty: true,
        width_config: Some(width_config(width)),
        ..Default::default()
    })
}

/// The block of an `st.tabs`, which holds one `tab` block per tab. Tabs
/// bound to the URL have their `query_param_key`, and the label of their
/// default tab for the URL to omit.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    *, default_tab_index, id, block_id, allow_empty, width, height,
    query_param_key = None, default_tab_label = None
))]
fn tab_container(
    default_tab_index: i32,
    id: Option<String>,
    block_id: Option<String>,
    allow_empty: bool,
    width: Size,
    height: Size,
    query_param_key: Option<String>,
    default_tab_label: Option<String>,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::TabContainer(TabContainer {
            default_tab_index,
            id,
            query_param_key,
            default_tab_label,
        })),
        allow_empty,
        id: block_id,
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        ..Default::default()
    })
}

#[pyfunction]
#[pyo3(signature = (*, label))]
fn tab(label: String) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Tab(Tab { label })),
        allow_empty: true,
        ..Default::default()
    })
}

/// The block of an `st.card`, whose children are its body, then its
/// `header_extras`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (*, label, icon, caption, help, border, elevated, width, height, id))]
fn card(
    label: String,
    icon: String,
    caption: String,
    help: String,
    border: bool,
    elevated: bool,
    width: Size,
    height: Size,
    id: Option<String>,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Card(Card {
            label,
            icon,
            caption,
            help,
            border,
            elevated,
        })),
        allow_empty: true,
        id,
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        ..Default::default()
    })
}

/// The block of an `st.popover`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    *, label, help, disabled, icon, popover_type, open, id, wrap, block_id, width, size
))]
fn popover(
    label: String,
    help: String,
    disabled: bool,
    icon: String,
    popover_type: String,
    open: bool,
    id: Option<String>,
    wrap: Option<bool>,
    block_id: Option<String>,
    width: Size,
    size: i32,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Popover(Popover {
            label,
            help,
            disabled,
            icon,
            r#type: popover_type,
            open: Some(open),
            id,
            wrap,
            size,
        })),
        allow_empty: true,
        id: block_id,
        width_config: Some(width_config(width)),
        ..Default::default()
    })
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_message, m)?)?;
    m.add_function(wrap_pyfunction!(status_block, m)?)?;
    m.add_function(wrap_pyfunction!(dialog, m)?)?;
    m.add_function(wrap_pyfunction!(grid_container, m)?)?;
    m.add_function(wrap_pyfunction!(flex_container, m)?)?;
    m.add_function(wrap_pyfunction!(column, m)?)?;
    m.add_function(wrap_pyfunction!(expandable, m)?)?;
    m.add_function(wrap_pyfunction!(tab_container, m)?)?;
    m.add_function(wrap_pyfunction!(tab, m)?)?;
    m.add_function(wrap_pyfunction!(popover, m)?)?;
    m.add_function(wrap_pyfunction!(card, m)?)?;
    m.add_function(wrap_pyfunction!(transparent_block, m)?)?;
    Ok(())
}
