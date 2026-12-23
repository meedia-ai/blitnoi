// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Native element commands, called by the `blitnoi` Python API.
//!
//! The Python layer checks arguments with Streamlit's rules and messages;
//! these functions build the protobuf elements, which never exist in Python.
//! Each returns a [`Delta`] that the Python layer places on the page.

use blitnoi_proto::markdown::Type as MarkdownType;
use blitnoi_proto::streamlit::height_config::HeightSpec;
use blitnoi_proto::streamlit::text_alignment_config::Alignment;
use blitnoi_proto::streamlit::width_config::WidthSpec;
use blitnoi_proto::streamlit::{HeightConfig, TextAlignmentConfig, WidthConfig};
use blitnoi_proto::{
    Alert, Block, Code, Element, Exception, Heading, Json, Markdown, Metric, Spinner, Text, block,
    element,
};
use blitnoi_proto::{
    ArrowData, ArrowDataframe, ArrowTable, ArrowTableStyler, BidiComponent, ComponentInstance,
    MixedData, SpecialArg, bidi_component, special_arg,
};
use blitnoi_proto::{
    Balloons, Empty, Help, Html, IFrame, Member, Progress, Skeleton, Snow, Space, Toast, i_frame,
    member,
};
use bytes::Bytes;
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use pyo3::types::PyString;

use crate::delta::Delta;
use crate::layouts::gap_config;

/// A width or height: `"stretch"`, `"content"` or a number of pixels.
#[derive(Clone)]
pub(crate) enum Size {
    Pixels(u32),
    Keyword(String),
}

// A keyword, the most common, is taken for what it is: trying a number
// first made and dropped a TypeError for each, some 330 ns an argument.
impl<'a, 'py> FromPyObject<'a, 'py> for Size {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        if let Ok(keyword) = obj.cast::<PyString>() {
            return Ok(Self::Keyword(keyword.to_str()?.to_owned()));
        }
        obj.extract().map(Self::Pixels).map_err(|error: PyErr| {
            PyTypeError::new_err(format!(
                "a size is \"stretch\", \"content\" or a number of pixels: {error}"
            ))
        })
    }
}

pub(crate) fn width_config(width: Size) -> WidthConfig {
    let spec = match width {
        Size::Pixels(pixels) => WidthSpec::PixelWidth(pixels),
        Size::Keyword(keyword) if keyword == "content" => WidthSpec::UseContent(true),
        Size::Keyword(_) => WidthSpec::UseStretch(true),
    };
    WidthConfig {
        width_spec: Some(spec),
    }
}

pub(crate) fn height_config(height: Size) -> HeightConfig {
    let spec = match height {
        Size::Pixels(pixels) => HeightSpec::PixelHeight(pixels),
        Size::Keyword(keyword) if keyword == "content" => HeightSpec::UseContent(true),
        Size::Keyword(_) => HeightSpec::UseStretch(true),
    };
    HeightConfig {
        height_spec: Some(spec),
    }
}

fn text_alignment_config(text_alignment: &str) -> TextAlignmentConfig {
    let alignment = match text_alignment {
        "center" => Alignment::Center,
        "right" => Alignment::Right,
        "justify" => Alignment::Justify,
        _ => Alignment::Left,
    };
    TextAlignmentConfig {
        alignment: alignment.into(),
    }
}

#[expect(
    clippy::too_many_arguments,
    reason = "the arguments mirror the Python commands and the protobuf fields"
)]
#[pyfunction]
#[pyo3(signature = (tag, body, *, anchor, hide_anchor, help, divider, icon, wrap, width, text_alignment))]
fn heading(
    tag: String,
    body: String,
    anchor: String,
    hide_anchor: bool,
    help: String,
    divider: String,
    icon: String,
    wrap: bool,
    width: Size,
    text_alignment: &str,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        text_alignment_config: Some(text_alignment_config(text_alignment)),
        r#type: Some(element::Type::Heading(Heading {
            tag,
            anchor,
            body,
            help,
            hide_anchor,
            divider,
            wrap: Some(wrap),
            icon,
        })),
        ..Default::default()
    })
}

/// A markdown element that is not text: an `st.latex`, `st.divider` or
/// `st.badge`; `element_type` is a `Markdown.Type` number. The space around
/// a divider is a `GapSize` number or pixels, unset when both are.
#[pyfunction]
#[pyo3(signature = (body, *, element_type, help, width, gap_size = None, pixel_gap = None))]
fn markdown_element(
    body: String,
    element_type: i32,
    help: String,
    width: Size,
    gap_size: Option<i32>,
    pixel_gap: Option<u32>,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::Markdown(Markdown {
            body,
            element_type,
            help,
            gap_config: gap_config(gap_size, pixel_gap),
            ..Default::default()
        })),
        ..Default::default()
    })
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments of the Streamlit command, flags included"
)]
#[pyfunction]
#[pyo3(signature = (
    body, *, caption, allow_html, help, hide_anchors, wrap, width, text_alignment,
    unterminated_parsing=false,
))]
fn markdown(
    body: String,
    caption: bool,
    allow_html: bool,
    help: String,
    hide_anchors: bool,
    wrap: bool,
    width: Option<Size>,
    text_alignment: &str,
    unterminated_parsing: bool,
) -> Delta {
    let element_type = if caption {
        MarkdownType::Caption
    } else {
        MarkdownType::Native
    };
    Delta::element(Element {
        width_config: width.map(width_config),
        text_alignment_config: Some(text_alignment_config(text_alignment)),
        r#type: Some(element::Type::Markdown(Markdown {
            body,
            allow_html,
            element_type: element_type.into(),
            help,
            hide_anchors,
            wrap: Some(wrap),
            unterminated_parsing,
            gap_config: None,
        })),
        ..Default::default()
    })
}

#[pyfunction]
#[pyo3(signature = (body, *, help, wrap, width, text_alignment))]
fn text(body: String, help: String, wrap: bool, width: Size, text_alignment: &str) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        text_alignment_config: Some(text_alignment_config(text_alignment)),
        r#type: Some(element::Type::Text(Text {
            body,
            help,
            wrap: Some(wrap),
        })),
        ..Default::default()
    })
}

#[pyfunction]
#[pyo3(signature = (code_text, language, *, show_line_numbers, wrap_lines, height, width))]
fn code(
    code_text: String,
    language: String,
    show_line_numbers: bool,
    wrap_lines: bool,
    height: Size,
    width: Size,
) -> Delta {
    Delta::element(Element {
        height_config: Some(height_config(height)),
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::Code(Code {
            code_text,
            language,
            show_line_numbers,
            wrap_lines,
        })),
        ..Default::default()
    })
}

#[pyfunction]
#[pyo3(signature = (
    type_name, message, stack_trace, *, message_is_markdown, is_warning, is_streamlit_exception,
    width
))]
fn exception(
    type_name: String,
    message: String,
    stack_trace: Vec<String>,
    message_is_markdown: bool,
    is_warning: bool,
    is_streamlit_exception: bool,
    width: Size,
) -> Delta {
    Delta::element(Element {
        r#type: Some(element::Type::Exception(Exception {
            r#type: type_name,
            message,
            stack_trace,
            message_is_markdown,
            is_warning,
            is_streamlit_exception,
            width_config: Some(width_config(width)),
        })),
        ..Default::default()
    })
}

/// An `st.error`, `st.warning`, `st.info` or `st.success`: `format` is the
/// `Alert.Format` number.
#[pyfunction]
#[pyo3(signature = (body, *, format, icon, title, width))]
fn alert(body: String, format: i32, icon: String, title: String, width: Size) -> Delta {
    Delta::element(Element {
        r#type: Some(element::Type::Alert(Alert {
            blitnoi_describes: None,
            body,
            format,
            icon,
            width_config: Some(width_config(width)),
            title,
        })),
        ..Default::default()
    })
}

/// An `st.json`, whose body is already JSON.
#[pyfunction]
#[pyo3(signature = (body, *, expanded, max_expand_depth, width))]
fn json(body: String, expanded: bool, max_expand_depth: Option<i32>, width: Size) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::Json(Json {
            body,
            expanded,
            max_expand_depth,
        })),
        ..Default::default()
    })
}

/// An `st.metric`; `direction`, `color` and `chart_type` are the numbers of
/// their `Metric` enums.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    label, body, *, delta, direction, color, help, label_visibility, show_border,
    chart_data, chart_type, format, delta_description, icon, width, height
))]
fn metric(
    label: String,
    body: String,
    delta: String,
    direction: i32,
    color: i32,
    help: String,
    label_visibility: i32,
    show_border: bool,
    chart_data: Vec<f64>,
    chart_type: i32,
    format: String,
    delta_description: String,
    icon: String,
    width: Size,
    height: Size,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::Metric(Metric {
            label,
            body,
            delta,
            direction,
            color,
            help,
            label_visibility: Some(blitnoi_proto::LabelVisibility {
                value: label_visibility,
            }),
            show_border,
            chart_data,
            chart_type,
            format,
            delta_description,
            icon,
        })),
        ..Default::default()
    })
}

/// An `st.progress`, `value` in percent.
#[pyfunction]
#[pyo3(signature = (value, *, text, width))]
fn progress(value: u32, text: String, width: Size) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::Progress(Progress { value, text })),
        ..Default::default()
    })
}

/// An `st.toast`, which the browser shows once, for `duration` seconds, or
/// until closed when 0.
#[pyfunction]
#[pyo3(signature = (body, *, icon, duration))]
fn toast(body: String, icon: String, duration: i32) -> Delta {
    Delta::element(Element {
        has_one_shot_effect: Some(true),
        r#type: Some(element::Type::Toast(Toast {
            body,
            icon,
            duration: Some(duration),
        })),
        ..Default::default()
    })
}

/// An `st.empty`, a place for one element to come.
#[pyfunction]
fn empty() -> Delta {
    Delta::element(Element {
        r#type: Some(element::Type::Empty(Empty {})),
        ..Default::default()
    })
}

/// An `st.balloons`, which the browser shows once.
#[pyfunction]
fn balloons() -> Delta {
    Delta::element(Element {
        has_one_shot_effect: Some(true),
        r#type: Some(element::Type::Balloons(Balloons { show: true })),
        ..Default::default()
    })
}

/// An `st.snow`, which the browser shows once.
#[pyfunction]
fn snow() -> Delta {
    Delta::element(Element {
        has_one_shot_effect: Some(true),
        r#type: Some(element::Type::Snow(Snow { show: true })),
        ..Default::default()
    })
}

/// An `st.html`; `width` is None for HTML made of styles only, which goes
/// to the event container.
#[pyfunction]
#[pyo3(signature = (body, *, unsafe_allow_javascript, width))]
fn html(body: String, unsafe_allow_javascript: bool, width: Option<Size>) -> Delta {
    Delta::element(Element {
        width_config: width.map(width_config),
        r#type: Some(element::Type::Html(Html {
            body,
            unsafe_allow_javascript,
        })),
        ..Default::default()
    })
}

/// An `st.iframe`, showing a URL, or the HTML in `srcdoc` when given.
#[pyfunction]
#[pyo3(signature = (*, src, srcdoc, tab_index, width, height, scrolling = true, alt = None))]
fn iframe(
    src: Option<String>,
    srcdoc: Option<String>,
    tab_index: Option<i32>,
    width: Size,
    height: Size,
    scrolling: bool,
    alt: Option<String>,
) -> Delta {
    let source = srcdoc.map_or_else(
        || i_frame::Type::Src(src.unwrap_or_default()),
        i_frame::Type::Srcdoc,
    );
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::Iframe(IFrame {
            scrolling,
            tab_index,
            r#type: Some(source),
            alt,
        })),
        ..Default::default()
    })
}

/// The data of a component of `components.v2`: JSON, an Arrow table, raw
/// bytes, or JSON whose dataframes are Arrow tables by reference.
#[derive(FromPyObject)]
pub(crate) enum BidiData {
    #[pyo3(transparent)]
    Json(String),
    #[pyo3(transparent)]
    Bytes(PyBackedBytes),
    /// `(arrow_bytes, True)`: the flag only tells this variant apart.
    Arrow(
        PyBackedBytes,
        #[expect(dead_code, reason = "the flag only tells this variant apart")] bool,
    ),
    Mixed(String, Vec<(String, PyBackedBytes)>),
}

/// An instance of a component of `components.v2`, with its HTML, CSS and
/// JavaScript, inline or served from its asset folder, and its data.
#[pyfunction]
#[pyo3(name = "bidi_component", signature = (
    *, id, component_name, js_content, js_source_path, html_content, css_content,
    css_source_path, form_id, isolate_styles, data, width, height
))]
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
fn bidi_component_element(
    id: String,
    component_name: String,
    js_content: String,
    js_source_path: String,
    html_content: String,
    css_content: String,
    css_source_path: String,
    form_id: String,
    isolate_styles: bool,
    data: Option<BidiData>,
    width: Size,
    height: Size,
) -> Delta {
    let data = data.map(|data| match data {
        BidiData::Json(json) => bidi_component::Data::Json(json),
        BidiData::Bytes(bytes) => bidi_component::Data::Bytes(Bytes::from_owner(bytes)),
        BidiData::Arrow(bytes, _) => bidi_component::Data::ArrowData(ArrowData {
            data: Bytes::from_owner(bytes),
            styler: None,
        }),
        BidiData::Mixed(json, blobs) => bidi_component::Data::Mixed(MixedData {
            json,
            arrow_blobs: blobs
                .into_iter()
                .map(|(key, bytes)| {
                    (
                        key,
                        ArrowData {
                            data: Bytes::from_owner(bytes),
                            styler: None,
                        },
                    )
                })
                .collect(),
        }),
    });
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        r#type: Some(element::Type::BidiComponent(BidiComponent {
            id,
            component_name,
            js_content: Some(js_content),
            js_source_path: Some(js_source_path),
            form_id,
            html_content: Some(html_content),
            css_content: Some(css_content),
            css_source_path: Some(css_source_path),
            isolate_styles,
            data,
        })),
        ..Default::default()
    })
}

/// An Arrow table a custom component gets: its data, index and columns as
/// Arrow IPC streams, and what a pandas Styler adds (uuid, caption, CSS
/// rules, display values).
type ArrowArg = (
    PyBackedBytes,
    PyBackedBytes,
    PyBackedBytes,
    Option<(String, String, String, PyBackedBytes)>,
);

/// An instance of a custom component of `components.v1`: its arguments as
/// JSON, and those JSON cannot hold, as `(key, bytes, arrow table)` with
/// one of the two, in their order.
#[pyfunction]
#[pyo3(signature = (*, id, component_name, url, form_id, json_args, special_args, tab_index))]
fn component_instance(
    id: String,
    component_name: String,
    url: Option<String>,
    form_id: String,
    json_args: String,
    special_args: Vec<(String, Option<PyBackedBytes>, Option<ArrowArg>)>,
    tab_index: Option<i32>,
) -> Delta {
    let special_args = special_args
        .into_iter()
        .map(|(key, bytes, arrow)| SpecialArg {
            key,
            value: match (bytes, arrow) {
                (Some(bytes), _) => Some(special_arg::Value::Bytes(Bytes::from_owner(bytes))),
                (None, Some((data, index, columns, styler))) => {
                    Some(special_arg::Value::ArrowDataframe(ArrowDataframe {
                        data: Some(ArrowTable {
                            data: Bytes::from_owner(data),
                            index: Bytes::from_owner(index),
                            columns: Bytes::from_owner(columns),
                            styler: styler.map(|(uuid, caption, styles, display_values)| {
                                ArrowTableStyler {
                                    uuid,
                                    caption,
                                    styles,
                                    display_values: Bytes::from_owner(display_values),
                                }
                            }),
                        }),
                        height: 0,
                        width: 0,
                    }))
                }
                (None, None) => None,
            },
        })
        .collect();
    Delta::element(Element {
        r#type: Some(element::Type::ComponentInstance(ComponentInstance {
            id,
            json_args,
            special_args,
            component_name,
            url: url.unwrap_or_default(),
            form_id,
            tab_index,
        })),
        ..Default::default()
    })
}

/// The element of an `st.skeleton`, sized by its layout.
#[pyfunction]
#[pyo3(signature = (*, width, height))]
fn skeleton(width: Size, height: Option<Size>) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: height.map(height_config),
        r#type: Some(element::Type::Skeleton(Skeleton::default())),
        ..Default::default()
    })
}

/// The rem sizes of `st.space`, as in Streamlit's `SIZE_TO_REM_MAPPING`.
fn space_rem(keyword: &str) -> Option<f32> {
    Some(match keyword {
        "xxsmall" => 0.25,
        "xsmall" => 0.5,
        "small" => 0.75,
        "medium" => 2.5,
        "large" => 4.25,
        "xlarge" => 6.0,
        "xxlarge" => 8.0,
        _ => return None,
    })
}

/// An `st.space`, as wide and as high as `size`.
#[pyfunction]
fn space(size: Size) -> Delta {
    let rem = match &size {
        Size::Keyword(keyword) => space_rem(keyword),
        Size::Pixels(_) => None,
    };
    let (width, height) = rem.map_or_else(
        || (width_config(size.clone()), height_config(size)),
        |rem| {
            (
                WidthConfig {
                    width_spec: Some(WidthSpec::RemWidth(rem)),
                },
                HeightConfig {
                    height_spec: Some(HeightSpec::RemHeight(rem)),
                },
            )
        },
    );
    Delta::element(Element {
        width_config: Some(width),
        height_config: Some(height),
        r#type: Some(element::Type::Space(Space {})),
        ..Default::default()
    })
}

/// A member in `st.help`: name, type, and a value or else a doc string.
type HelpMember = (String, String, Option<String>, Option<String>);

/// An `st.help`, whose fields the Python layer reads from the object.
#[pyfunction]
#[pyo3(signature = (*, name, r#type, doc_string, value, members, width))]
fn help_info(
    name: String,
    r#type: String,
    doc_string: String,
    value: String,
    members: Vec<HelpMember>,
    width: Size,
) -> Delta {
    let members = members
        .into_iter()
        .map(
            |(member_name, member_type, member_value, member_doc)| Member {
                name: member_name,
                r#type: member_type,
                contents: member_value
                    .map(member::Contents::Value)
                    .or_else(|| member_doc.map(member::Contents::DocString)),
            },
        )
        .collect();
    Delta::element(Element {
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::HelpInfo(Help {
            doc_string,
            r#type,
            name,
            value,
            members,
        })),
        ..Default::default()
    })
}

/// The element of an `st.spinner`, which goes out as a transient;
/// `in_skeleton_slot` when it runs inside a `with st.skeleton()` block,
/// whose skeleton then shows its text.
#[pyfunction]
#[pyo3(signature = (text, *, cache, show_time, width, in_skeleton_slot = false))]
fn spinner(
    text: String,
    cache: bool,
    show_time: bool,
    width: Size,
    in_skeleton_slot: bool,
) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        r#type: Some(element::Type::Spinner(Spinner {
            text,
            cache,
            show_time,
            in_skeleton_slot,
        })),
        ..Default::default()
    })
}

/// The block of an `st.form`, which holds the form's widgets; with
/// `blitnoi_form_clear`, the patched frontend clears the form, and with
/// `blitnoi_form_focus`, it moves focus to its first field in error
/// (`docs/specs/speci_issue_7165.md`, FR-17 and option B).
#[pyfunction]
#[pyo3(signature = (
    form_id, *, clear_on_submit, enter_to_submit, border, width, height,
    blitnoi_form_clear=None, blitnoi_form_focus=None,
))]
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
fn form(
    form_id: String,
    clear_on_submit: bool,
    enter_to_submit: bool,
    border: bool,
    width: Size,
    height: Size,
    blitnoi_form_clear: Option<u32>,
    blitnoi_form_focus: Option<u32>,
) -> Delta {
    Delta::block(Block {
        r#type: Some(block::Type::Form(block::Form {
            form_id,
            clear_on_submit,
            border,
            enter_to_submit,
        })),
        width_config: Some(width_config(width)),
        height_config: Some(height_config(height)),
        blitnoi_form_clear,
        blitnoi_form_focus,
        ..Default::default()
    })
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(component_instance, m)?)?;
    m.add_function(wrap_pyfunction!(bidi_component_element, m)?)?;
    m.add_function(wrap_pyfunction!(heading, m)?)?;
    m.add_function(wrap_pyfunction!(markdown, m)?)?;
    m.add_function(wrap_pyfunction!(markdown_element, m)?)?;
    m.add_function(wrap_pyfunction!(text, m)?)?;
    m.add_function(wrap_pyfunction!(code, m)?)?;
    m.add_function(wrap_pyfunction!(exception, m)?)?;
    m.add_function(wrap_pyfunction!(form, m)?)?;
    m.add_function(wrap_pyfunction!(alert, m)?)?;
    m.add_function(wrap_pyfunction!(json, m)?)?;
    m.add_function(wrap_pyfunction!(metric, m)?)?;
    m.add_function(wrap_pyfunction!(spinner, m)?)?;
    m.add_function(wrap_pyfunction!(progress, m)?)?;
    m.add_function(wrap_pyfunction!(toast, m)?)?;
    m.add_function(wrap_pyfunction!(empty, m)?)?;
    m.add_function(wrap_pyfunction!(balloons, m)?)?;
    m.add_function(wrap_pyfunction!(snow, m)?)?;
    m.add_function(wrap_pyfunction!(html, m)?)?;
    m.add_function(wrap_pyfunction!(iframe, m)?)?;
    m.add_function(wrap_pyfunction!(skeleton, m)?)?;
    m.add_function(wrap_pyfunction!(space, m)?)?;
    m.add_function(wrap_pyfunction!(help_info, m)?)?;
    Ok(())
}
