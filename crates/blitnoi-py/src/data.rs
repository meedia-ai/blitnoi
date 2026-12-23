// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Native data elements: `st.dataframe`, `st.table` and the charts.
//!
//! Their data arrives as an Arrow IPC stream, which pyarrow builds as in
//! Streamlit; it goes to the browser as is. A pandas Styler adds its CSS and
//! its display values, another Arrow stream.

use std::collections::HashMap;

use blitnoi_proto::arrow_data::PandasStyler;
use blitnoi_proto::lazy_dataframe::AccessMode;
use blitnoi_proto::{
    ArrowData, ArrowNamedDataSet, Dataframe, Element, LazyDataframe, PlotlyChart, Table,
    VegaLiteChart, element,
};
use blitnoi_proto::{DeckGlJsonChart, EChartsChart, GraphVizChart};
use bytes::Bytes;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;

use crate::delta::Delta;
use crate::elements::{Size, height_config, width_config};

/// A Styler's output: its uuid, caption, CSS rules and display values.
struct Styler {
    uuid: String,
    caption: String,
    styles: String,
    display_values: Bytes,
}

/// Arrow data, with the bytes Python made as they are: neither building the
/// element nor copying it for `st.cache_data` copies them.
fn arrow_data(data: PyBackedBytes, styler: Option<Styler>) -> ArrowData {
    ArrowData {
        data: Bytes::from_owner(data),
        styler: styler.map(|styler| PandasStyler {
            uuid: styler.uuid,
            caption: styler.caption,
            styles: styler.styles,
            display_values: styler.display_values,
        }),
    }
}

/// The Styler arguments of a native command, if the data came from one.
fn styler(
    uuid: Option<String>,
    caption: String,
    styles: String,
    display_values: Option<PyBackedBytes>,
) -> Option<Styler> {
    Some(Styler {
        uuid: uuid?,
        caption,
        styles,
        display_values: display_values.map(Bytes::from_owner).unwrap_or_default(),
    })
}

/// An `st.dataframe`, read-only; `columns` is its column config as JSON.
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments Python passes, flags included"
)]
#[pyfunction]
/// A dataframe with selections or edits is a widget, with an `id`: its
/// `selection_mode` holds `Dataframe.SelectionMode` numbers, its
/// `editing_mode` is a `Dataframe.EditingMode` number, and the buttons of
/// its button columns are widgets too, by column. A lazy dataframe has no
/// `data`: its `lazy_source_id` names the source the browser asks for rows,
/// and `lazy_initial_chunk` holds its schema and first rows.
#[pyo3(signature = (
    data, *, styler_uuid, styler_caption, styler_styles, styler_display_values, columns,
    column_order, row_height, placeholder, width, height, id = String::new(),
    editing_mode = 0, disabled = false, form_id = String::new(), selection_mode = Vec::new(),
    selection_state = None, selection_default = None, button_click_widgets = HashMap::new(),
    set_value = false, lazy_source_id = None, lazy_row_count = None, lazy_page_size = 0,
    lazy_sortable = false, lazy_initial_chunk = None, alt = None,
    sparsify = None, ignore_rerun = false
))]
fn dataframe(
    data: PyBackedBytes,
    styler_uuid: Option<String>,
    styler_caption: String,
    styler_styles: String,
    styler_display_values: Option<PyBackedBytes>,
    columns: String,
    column_order: Vec<String>,
    row_height: Option<u32>,
    placeholder: Option<String>,
    width: Size,
    height: Option<Size>,
    id: String,
    editing_mode: i32,
    disabled: bool,
    form_id: String,
    selection_mode: Vec<i32>,
    selection_state: Option<String>,
    selection_default: Option<String>,
    button_click_widgets: HashMap<String, String>,
    set_value: bool,
    lazy_source_id: Option<String>,
    lazy_row_count: Option<u64>,
    lazy_page_size: u32,
    lazy_sortable: bool,
    lazy_initial_chunk: Option<PyBackedBytes>,
    alt: Option<String>,
    sparsify: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let styler = styler(
        styler_uuid,
        styler_caption,
        styler_styles,
        styler_display_values,
    );
    let lazy_data = lazy_source_id.map(|source_id| LazyDataframe {
        source_id,
        row_count: lazy_row_count,
        page_size: lazy_page_size,
        // Sources whose rows can be read in any order, the only kind yet.
        access_mode: AccessMode::RandomAccess.into(),
        initial_chunk: Some(ArrowData {
            data: lazy_initial_chunk
                .map(Bytes::from_owner)
                .unwrap_or_default(),
            styler: None,
        }),
        sortable: lazy_sortable,
    });
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: height.map(height_config),
        has_one_shot_effect: set_value.then_some(true),
        r#type: Some(element::Type::Dataframe(Dataframe {
            // The rows of a lazy dataframe come on demand.
            arrow_data: lazy_data.is_none().then(|| arrow_data(data, styler)),
            id,
            columns,
            editing_mode,
            disabled,
            form_id,
            column_order,
            selection_mode,
            row_height,
            placeholder,
            selection_state,
            selection_default,
            button_click_widgets,
            lazy_data,
            alt,
            ignore_rerun,
            blitnoi_sparsify: sparsify,
        })),
        ..Default::default()
    })
}

/// A Vega-Lite chart, which Streamlit's other chart commands also build:
/// `spec` is its JSON, `data` its main data and `datasets` its named data, as
/// Arrow. Selections give it an `id`, its `selection_mode` and its `form_id`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    spec, *, data, datasets, use_container_width, theme, id, selection_mode, form_id,
    width, height, alt = None
))]
fn vega_lite_chart(
    spec: String,
    data: Option<PyBackedBytes>,
    datasets: Vec<(String, PyBackedBytes)>,
    use_container_width: bool,
    theme: String,
    id: String,
    selection_mode: Vec<String>,
    form_id: String,
    width: Size,
    height: Size,
    alt: Option<String>,
) -> Delta {
    let datasets = datasets
        .into_iter()
        .map(|(name, table)| ArrowNamedDataSet {
            name,
            has_name: true,
            data: Some(arrow_data(table, None)),
        })
        .collect();
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::VegaLiteChart(VegaLiteChart {
            spec,
            data: data.map(|data| arrow_data(data, None)),
            datasets,
            use_container_width,
            theme,
            id,
            selection_mode,
            form_id,
            alt,
        })),
        ..Default::default()
    })
}

/// An `st.plotly_chart`: `spec` is the figure's JSON and `config` Plotly's
/// config as JSON; `selection_mode` holds `PlotlyChart.SelectionMode` numbers.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    spec, *, config, theme, id, selection_mode, form_id, width, height, alt = None
))]
fn plotly_chart(
    spec: String,
    config: String,
    theme: String,
    id: String,
    selection_mode: Vec<i32>,
    form_id: String,
    width: Size,
    height: Size,
    alt: Option<String>,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::PlotlyChart(PlotlyChart {
            theme,
            id,
            selection_mode,
            form_id,
            spec,
            config,
            alt,
        })),
        ..Default::default()
    })
}

/// An `st.graphviz_chart`: `spec` is the graph in the DOT language.
#[pyfunction]
#[pyo3(signature = (spec, *, engine, element_id, width, height, alt = None))]
fn graphviz_chart(
    spec: String,
    engine: String,
    element_id: String,
    width: Size,
    height: Size,
    alt: Option<String>,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::GraphvizChart(GraphVizChart {
            spec,
            element_id,
            engine,
            alt,
        })),
        ..Default::default()
    })
}

/// An `st.echarts_chart`: `spec` is the `ECharts` option object as JSON,
/// `renderer` an `EChartsChart.Renderer` number, and `datasets` the Arrow
/// tables the option's `dataset.source` names, by name.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    spec, *, theme, id, renderer, width, height, alt = None, datasets = Vec::new(),
    form_id = String::new(), selection_activated = false
))]
fn echarts_chart(
    spec: String,
    theme: String,
    id: String,
    renderer: i32,
    width: Size,
    height: Size,
    alt: Option<String>,
    datasets: Vec<(String, PyBackedBytes)>,
    form_id: String,
    selection_activated: bool,
) -> Delta {
    let datasets = datasets
        .into_iter()
        .map(|(name, table)| ArrowNamedDataSet {
            name,
            has_name: true,
            data: Some(arrow_data(table, None)),
        })
        .collect();
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::EchartsChart(EChartsChart {
            spec,
            theme,
            id,
            renderer,
            alt,
            datasets,
            form_id,
            selection_activated,
        })),
        ..Default::default()
    })
}

/// An `st.map` or `st.pydeck_chart`: `json` is the deck.gl chart;
/// `selection_mode` holds `DeckGlJsonChart.SelectionMode` numbers.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    json, *, tooltip, id, mapbox_token, selection_mode, form_id, width, height, alt = None
))]
fn deck_gl_json_chart(
    json: String,
    tooltip: String,
    id: String,
    mapbox_token: String,
    selection_mode: Vec<i32>,
    form_id: String,
    width: Size,
    height: Size,
    alt: Option<String>,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::DeckGlJsonChart(DeckGlJsonChart {
            json,
            tooltip,
            id,
            mapbox_token,
            selection_mode,
            form_id,
            alt,
        })),
        ..Default::default()
    })
}

/// An `st.table`; `border_mode` is the `Table.BorderMode` number.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    data, *, styler_uuid, styler_caption, styler_styles, styler_display_values,
    border_mode, hide_index, hide_header, width, height, alt = None
))]
fn table(
    data: PyBackedBytes,
    styler_uuid: Option<String>,
    styler_caption: String,
    styler_styles: String,
    styler_display_values: Option<PyBackedBytes>,
    border_mode: i32,
    hide_index: bool,
    hide_header: bool,
    width: Size,
    height: Size,
    alt: Option<String>,
) -> Delta {
    let styler = styler(
        styler_uuid,
        styler_caption,
        styler_styles,
        styler_display_values,
    );
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::Table(Table {
            arrow_data: Some(arrow_data(data, styler)),
            border_mode,
            hide_index,
            hide_header,
            alt,
        })),
        ..Default::default()
    })
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dataframe, m)?)?;
    m.add_function(wrap_pyfunction!(table, m)?)?;
    m.add_function(wrap_pyfunction!(vega_lite_chart, m)?)?;
    m.add_function(wrap_pyfunction!(plotly_chart, m)?)?;
    m.add_function(wrap_pyfunction!(graphviz_chart, m)?)?;
    m.add_function(wrap_pyfunction!(echarts_chart, m)?)?;
    m.add_function(wrap_pyfunction!(deck_gl_json_chart, m)?)?;
    Ok(())
}
