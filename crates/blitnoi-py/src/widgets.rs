// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Native widget commands, called by the `blitnoi` Python API.
//!
//! As for the other elements, the Python layer checks arguments and resolves
//! values with Streamlit's rules; these functions only build the protobufs.
//! Enum fields are passed as their protobuf numbers. `form_id` names the
//! form the widget belongs to, if any.

use blitnoi_proto::button_group::Option as ButtonGroupOption;
use blitnoi_proto::checkbox::StyleType as CheckboxStyle;
use blitnoi_proto::date_input::QuickSelectOption;
use blitnoi_proto::slider::Type as SliderType;
use blitnoi_proto::{
    AudioInput, CameraInput, ChatInput, DateTimeInput, Feedback, LinkButton, MenuButton, PageLink,
    Pagination,
};
use blitnoi_proto::{
    Button, ButtonGroup, Checkbox, ColorPicker, DateInput, DownloadButton, Element, FileUploader,
    LabelVisibility, MultiSelect, NumberInput, Radio, Selectbox, Slider, TextArea, TextInput,
    TimeInput, element,
};
use pyo3::prelude::*;

use crate::delta::Delta;
use crate::elements::{Size, height_config, width_config};

#[expect(
    clippy::unnecessary_wraps,
    reason = "the value of an optional field, which the protobuf takes as an `Option`"
)]
const fn label_visibility(value: i32) -> Option<LabelVisibility> {
    Some(LabelVisibility { value })
}

/// When the server sets the value, the frontend must apply it right away.
fn widget(widget: element::Type, width: Size, height: Option<Size>, set_value: bool) -> Delta {
    Delta::element(Element {
        width_config: Some(width_config(width)),
        height_config: height.map(height_config),
        has_one_shot_effect: set_value.then_some(true),
        r#type: Some(widget),
        ..Default::default()
    })
}

#[expect(
    clippy::too_many_arguments,
    reason = "the arguments mirror the protobuf fields, which are many"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, help, is_form_submitter, form_id, button_type, disabled, icon,
    icon_position, shortcut, wrap, width, size, skip_validation = false
))]
fn button(
    id: String,
    label: String,
    help: String,
    is_form_submitter: bool,
    form_id: String,
    button_type: String,
    disabled: bool,
    icon: String,
    icon_position: i32,
    shortcut: String,
    wrap: Option<bool>,
    width: Size,
    size: i32,
    skip_validation: bool,
) -> Delta {
    let button = Button {
        id,
        label,
        help,
        is_form_submitter,
        form_id,
        r#type: button_type,
        disabled,
        icon,
        icon_position,
        shortcut,
        wrap,
        size,
        // Only a submit button that skips validation says so.
        blitnoi_skip_validation: skip_validation.then_some(true),
        ..Default::default()
    };
    widget(element::Type::Button(button), width, None, false)
}

/// An `st.link_button`; it has an ID when clicks rerun the app, and
/// `icon_position` is a `ButtonLikeIconPosition` number.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, url, help, button_type, disabled, icon, icon_position, shortcut,
    ignore_rerun, wrap, width, size
))]
fn link_button(
    id: String,
    label: String,
    url: String,
    help: String,
    button_type: String,
    disabled: bool,
    icon: String,
    icon_position: i32,
    shortcut: String,
    ignore_rerun: bool,
    wrap: Option<bool>,
    width: Size,
    size: i32,
) -> Delta {
    let link_button = LinkButton {
        id,
        label,
        help,
        url,
        disabled,
        use_container_width: false,
        r#type: button_type,
        icon,
        shortcut,
        icon_position,
        ignore_rerun,
        wrap,
        size,
    };
    widget(element::Type::LinkButton(link_button), width, None, false)
}

/// An `st.menu_button`, whose options are their labels.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (id, label, *, options, help, button_type, disabled, icon, wrap, width, size))]
fn menu_button(
    id: String,
    label: String,
    options: Vec<String>,
    help: String,
    button_type: String,
    disabled: bool,
    icon: String,
    wrap: Option<bool>,
    width: Size,
    size: i32,
) -> Delta {
    let menu_button = MenuButton {
        id,
        label,
        options,
        help,
        r#type: button_type,
        disabled,
        icon,
        wrap,
        size,
    };
    widget(element::Type::MenuButton(menu_button), width, None, false)
}

/// An `st.feedback`; `feedback_type` is a `Feedback.FeedbackType` number.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, *, feedback_type, default, disabled, form_id, value, set_value, width, ignore_rerun = false,
    query_param_key = None
))]
fn feedback(
    id: String,
    feedback_type: i32,
    default: Option<u32>,
    disabled: bool,
    form_id: String,
    value: Option<u32>,
    set_value: bool,
    width: Size,
    ignore_rerun: bool,
    query_param_key: Option<String>,
) -> Delta {
    let feedback = Feedback {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        query_param_key,
        id,
        r#type: feedback_type,
        default,
        disabled,
        form_id,
        value,
        set_value,
        ignore_rerun,
    };
    widget(element::Type::Feedback(feedback), width, None, set_value)
}

/// An `st.pagination`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, *, num_pages, default, max_visible_pages, disabled, form_id, value, set_value, width,
    query_param_key = None, ignore_rerun = false
))]
fn pagination(
    id: String,
    num_pages: u32,
    default: u32,
    max_visible_pages: Option<u32>,
    disabled: bool,
    form_id: String,
    value: u32,
    set_value: bool,
    width: Size,
    query_param_key: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let pagination = Pagination {
        id,
        num_pages,
        default,
        max_visible_pages,
        disabled,
        form_id,
        value,
        set_value,
        query_param_key,
        ignore_rerun,
    };
    widget(
        element::Type::Pagination(pagination),
        width,
        None,
        set_value,
    )
}

/// An `st.audio_input`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, help, form_id, disabled, label_visibility, sample_rate, width, ignore_rerun = false
))]
fn audio_input(
    id: String,
    label: String,
    help: String,
    form_id: String,
    disabled: bool,
    label_visibility: i32,
    sample_rate: Option<i32>,
    width: Size,
    ignore_rerun: bool,
) -> Delta {
    let audio_input = AudioInput {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        id,
        label,
        help,
        form_id,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        sample_rate,
        ignore_rerun,
    };
    widget(element::Type::AudioInput(audio_input), width, None, false)
}

/// An `st.camera_input`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, help, form_id, disabled, label_visibility, resolution_height, width,
    ignore_rerun = false
))]
fn camera_input(
    id: String,
    label: String,
    help: String,
    form_id: String,
    disabled: bool,
    label_visibility: i32,
    resolution_height: Option<i32>,
    width: Size,
    ignore_rerun: bool,
) -> Delta {
    let camera_input = CameraInput {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        id,
        label,
        help,
        form_id,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        resolution_height,
        ignore_rerun,
    };
    widget(element::Type::CameraInput(camera_input), width, None, false)
}

/// An `st.datetime_input`: datetimes travel as "YYYY-MM-DDTHH:MM".
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, default, min, max, help, form_id, value, set_value, disabled,
    label_visibility, format, step, width, query_param_key = None, ignore_rerun = false,
    required = false
))]
fn date_time_input(
    id: String,
    label: String,
    default: Vec<String>,
    min: String,
    max: String,
    help: String,
    form_id: String,
    value: Vec<String>,
    set_value: bool,
    disabled: bool,
    label_visibility: i32,
    format: String,
    step: i64,
    width: Size,
    query_param_key: Option<String>,
    ignore_rerun: bool,
    required: bool,
) -> Delta {
    let date_time_input = DateTimeInput {
        blitnoi_validation_error: None,
        required,
        id,
        label,
        default,
        min,
        max,
        help,
        form_id,
        value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        format,
        step,
        is_range: false,
        query_param_key,
        ignore_rerun,
    };
    widget(
        element::Type::DateTimeInput(date_time_input),
        width,
        None,
        set_value,
    )
}

/// An `st.page_link`; `icon_position` is a `ButtonLikeIconPosition` number.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    page, *, label, icon, page_script_hash, help, disabled, external, query_string,
    icon_position, width
))]
fn page_link(
    page: String,
    label: String,
    icon: String,
    page_script_hash: String,
    help: String,
    disabled: bool,
    external: bool,
    query_string: String,
    icon_position: i32,
    width: Size,
) -> Delta {
    let page_link = PageLink {
        page,
        label,
        icon,
        page_script_hash,
        help,
        use_container_width: None,
        disabled,
        external,
        query_string,
        icon_position,
    };
    widget(element::Type::PageLink(page_link), width, None, false)
}

/// An `st.chat_input`: `accept_file` and `submit_mode` are `ChatInput` enum
/// numbers; `value` goes out when the server sets it.
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the flags are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    id, placeholder, *, max_chars, disabled, value, set_value, accept_file, file_type,
    max_upload_size_mb, accept_audio, audio_sample_rate, submit_mode, width, height,
    is_auto_positioned_at_bottom = false
))]
fn chat_input(
    id: String,
    placeholder: String,
    max_chars: u32,
    disabled: bool,
    value: String,
    set_value: bool,
    accept_file: i32,
    file_type: Vec<String>,
    max_upload_size_mb: i32,
    accept_audio: bool,
    audio_sample_rate: Option<i32>,
    submit_mode: i32,
    width: Size,
    height: Size,
    is_auto_positioned_at_bottom: bool,
) -> Delta {
    let chat_input = ChatInput {
        id,
        placeholder,
        max_chars,
        disabled,
        value,
        set_value,
        default: String::new(),
        accept_file,
        file_type,
        max_upload_size_mb,
        accept_audio,
        audio_sample_rate,
        submit_mode,
        is_auto_positioned_at_bottom,
    };
    widget(
        element::Type::ChatInput(chat_input),
        width,
        Some(height),
        set_value,
    )
}

/// An `st.download_button`: its file is at `url`, or made when clicked for
/// a `deferred_file_id`.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, help, url, deferred_file_id, button_type, disabled, icon, icon_position,
    ignore_rerun, shortcut, wrap, width, size
))]
fn download_button(
    id: String,
    label: String,
    help: String,
    url: String,
    deferred_file_id: Option<String>,
    button_type: String,
    disabled: bool,
    icon: String,
    icon_position: i32,
    ignore_rerun: bool,
    shortcut: String,
    wrap: Option<bool>,
    width: Size,
    size: i32,
) -> Delta {
    let button = DownloadButton {
        id,
        label,
        default: false,
        help,
        url,
        disabled,
        r#type: button_type,
        icon,
        ignore_rerun,
        deferred_file_id,
        shortcut,
        icon_position,
        wrap,
        size,
        ..Default::default()
    };
    widget(element::Type::DownloadButton(button), width, None, false)
}

/// An `st.file_uploader`; `types` are the extensions and MIME types it
/// accepts.
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the flags are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, types, max_upload_size_mb, multiple_files, accept_directory, form_id,
    disabled, label_visibility, help, width, ignore_rerun = false
))]
fn file_uploader(
    id: String,
    label: String,
    types: Vec<String>,
    max_upload_size_mb: i32,
    multiple_files: bool,
    accept_directory: bool,
    form_id: String,
    disabled: bool,
    label_visibility: i32,
    help: String,
    width: Size,
    ignore_rerun: bool,
) -> Delta {
    let uploader = FileUploader {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        ignore_rerun,
        id,
        label,
        r#type: types,
        max_upload_size_mb,
        multiple_files,
        help,
        form_id,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        accept_directory,
    };
    widget(element::Type::FileUploader(uploader), width, None, false)
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments of the Streamlit command, flags included"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, help, disabled, label_visibility, toggle, wrap, width,
    set_value, value, query_param_key = None, ignore_rerun = false
))]
fn checkbox(
    id: String,
    label: String,
    form_id: String,
    default: bool,
    help: String,
    disabled: bool,
    label_visibility: i32,
    toggle: bool,
    wrap: Option<bool>,
    width: Size,
    set_value: bool,
    value: bool,
    query_param_key: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let style = if toggle {
        CheckboxStyle::Toggle
    } else {
        CheckboxStyle::Default
    };
    let checkbox = Checkbox {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        ignore_rerun,
        query_param_key,
        id,
        label,
        default,
        help,
        form_id,
        value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        r#type: style.into(),
        wrap,
    };
    widget(element::Type::Checkbox(checkbox), width, None, set_value)
}

#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, format, data_type, default, min, max, step, help, disabled,
    label_visibility, ignore_rerun, width, set_value, value, query_param_key = None
))]
fn slider(
    id: String,
    label: String,
    form_id: String,
    format: String,
    data_type: i32,
    default: Vec<f64>,
    min: f64,
    max: f64,
    step: f64,
    help: String,
    disabled: bool,
    label_visibility: i32,
    ignore_rerun: bool,
    width: Size,
    set_value: bool,
    value: Vec<f64>,
    query_param_key: Option<String>,
) -> Delta {
    let slider = Slider {
        query_param_key,
        id,
        form_id,
        label,
        format,
        data_type,
        default,
        min,
        max,
        step,
        value,
        set_value,
        help,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        r#type: SliderType::Slider.into(),
        ignore_rerun,
        ..Default::default()
    };
    widget(element::Type::Slider(slider), width, None, set_value)
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the flags are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, input_type, max_chars, help, autocomplete, placeholder,
    disabled, label_visibility, icon, validate_regex, validate_message, ignore_rerun,
    live_debounce_ms, width, set_value, value, query_param_key = None, required = false
))]
fn text_input(
    id: String,
    label: String,
    form_id: String,
    default: Option<String>,
    input_type: i32,
    max_chars: u32,
    help: String,
    autocomplete: String,
    placeholder: String,
    disabled: bool,
    label_visibility: i32,
    icon: String,
    validate_regex: Option<String>,
    validate_message: Option<String>,
    ignore_rerun: bool,
    live_debounce_ms: Option<u32>,
    width: Size,
    set_value: bool,
    value: Option<String>,
    query_param_key: Option<String>,
    required: bool,
) -> Delta {
    let text_input = TextInput {
        blitnoi_validation_error: None,
        required,
        query_param_key,
        id,
        label,
        default,
        r#type: input_type,
        max_chars,
        help,
        form_id,
        value,
        set_value,
        autocomplete,
        placeholder,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        icon,
        validate_regex,
        validate_message,
        ignore_rerun,
        live_debounce_ms,
    };
    widget(element::Type::TextInput(text_input), width, None, set_value)
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, max_chars, help, placeholder, disabled,
    label_visibility, height, width, set_value, value, query_param_key = None,
    ignore_rerun = false, required = false
))]
fn text_area(
    id: String,
    label: String,
    form_id: String,
    default: Option<String>,
    max_chars: u32,
    help: String,
    placeholder: String,
    disabled: bool,
    label_visibility: i32,
    height: Size,
    width: Size,
    set_value: bool,
    value: Option<String>,
    query_param_key: Option<String>,
    ignore_rerun: bool,
    required: bool,
) -> Delta {
    let text_area = TextArea {
        blitnoi_validation_error: None,
        required,
        ignore_rerun,
        query_param_key,
        id,
        label,
        default,
        max_chars,
        help,
        form_id,
        value,
        set_value,
        placeholder,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
    };
    widget(
        element::Type::TextArea(text_area),
        width,
        Some(height),
        set_value,
    )
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments of the Streamlit command, flags included"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, format, has_min, has_max, data_type, default, step, min, max,
    help, disabled, label_visibility, placeholder, icon, ignore_rerun, width, set_value, value,
    query_param_key = None, required = false
))]
fn number_input(
    id: String,
    label: String,
    form_id: String,
    format: String,
    has_min: bool,
    has_max: bool,
    data_type: i32,
    default: Option<f64>,
    step: f64,
    min: f64,
    max: f64,
    help: String,
    disabled: bool,
    label_visibility: i32,
    placeholder: String,
    icon: String,
    ignore_rerun: bool,
    width: Size,
    set_value: bool,
    value: Option<f64>,
    query_param_key: Option<String>,
    required: bool,
) -> Delta {
    let number_input = NumberInput {
        blitnoi_validation_error: None,
        required,
        query_param_key,
        id,
        label,
        form_id,
        format,
        has_min,
        has_max,
        data_type,
        default,
        step,
        min,
        max,
        help,
        value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        placeholder,
        icon,
        ignore_rerun,
    };
    widget(
        element::Type::NumberInput(number_input),
        width,
        None,
        set_value,
    )
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "Streamlit's parameters, four of them flags"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, options, help, placeholder, disabled,
    label_visibility, accept_new_options, filter_mode, ignore_rerun, width, set_value, raw_value,
    query_param_key = None, required = false, icon = String::new()
))]
fn selectbox(
    id: String,
    label: String,
    form_id: String,
    default: Option<i32>,
    options: Vec<String>,
    help: String,
    placeholder: String,
    disabled: bool,
    label_visibility: i32,
    accept_new_options: bool,
    filter_mode: i32,
    ignore_rerun: bool,
    width: Size,
    set_value: bool,
    raw_value: Option<String>,
    query_param_key: Option<String>,
    required: bool,
    icon: String,
) -> Delta {
    let selectbox = Selectbox {
        blitnoi_validation_error: None,
        required,
        icon,
        query_param_key,
        id,
        label,
        default,
        options,
        help,
        form_id,
        raw_value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        placeholder,
        accept_new_options: Some(accept_new_options),
        filter_mode,
        ignore_rerun,
    };
    widget(element::Type::Selectbox(selectbox), width, None, set_value)
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the flags are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, options, help, disabled, horizontal, label_visibility,
    captions, width, set_value, raw_value, query_param_key = None, ignore_rerun = false
))]
fn radio(
    id: String,
    label: String,
    form_id: String,
    default: Option<i32>,
    options: Vec<String>,
    help: String,
    disabled: bool,
    horizontal: bool,
    label_visibility: i32,
    captions: Vec<String>,
    width: Size,
    set_value: bool,
    raw_value: Option<String>,
    query_param_key: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let radio = Radio {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        ignore_rerun,
        query_param_key,
        id,
        label,
        form_id,
        default,
        options,
        help,
        raw_value,
        set_value,
        disabled,
        horizontal,
        label_visibility: self::label_visibility(label_visibility),
        captions,
    };
    widget(element::Type::Radio(radio), width, None, set_value)
}

#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the flags are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, options, help, disabled, label_visibility,
    max_selections, placeholder, accept_new_options, filter_mode, select_all, wrap, width,
    set_value, raw_values, query_param_key = None, ignore_rerun = false
))]
fn multiselect(
    id: String,
    label: String,
    form_id: String,
    default: Vec<i32>,
    options: Vec<String>,
    help: String,
    disabled: bool,
    label_visibility: i32,
    max_selections: i32,
    placeholder: String,
    accept_new_options: bool,
    filter_mode: i32,
    select_all: i32,
    wrap: Option<bool>,
    width: Size,
    set_value: bool,
    raw_values: Vec<String>,
    query_param_key: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let multiselect = MultiSelect {
        blitnoi_required: None,
        blitnoi_validation_error: None,
        ignore_rerun,
        query_param_key,
        id,
        label,
        default,
        options,
        help,
        form_id,
        raw_values,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        max_selections,
        placeholder,
        accept_new_options: Some(accept_new_options),
        filter_mode,
        wrap,
        select_all: Some(select_all),
    };
    widget(
        element::Type::Multiselect(multiselect),
        width,
        None,
        set_value,
    )
}

/// An `st.select_slider`: a slider over the indices of its options.
#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, options, help, disabled, label_visibility, ignore_rerun,
    width, set_value, raw_value, query_param_key = None
))]
fn select_slider(
    id: String,
    label: String,
    form_id: String,
    default: Vec<f64>,
    options: Vec<String>,
    help: String,
    disabled: bool,
    label_visibility: i32,
    ignore_rerun: bool,
    width: Size,
    set_value: bool,
    raw_value: Vec<String>,
    query_param_key: Option<String>,
) -> Delta {
    let slider = Slider {
        query_param_key,
        id,
        form_id,
        label,
        format: "%s".to_owned(),
        data_type: blitnoi_proto::slider::DataType::Int.into(),
        default,
        min: 0.0,
        max: f64::from(u32::try_from(options.len().saturating_sub(1)).unwrap_or(u32::MAX)),
        step: 1.0,
        options,
        raw_value,
        set_value,
        help,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        r#type: SliderType::SelectSlider.into(),
        ignore_rerun,
        ..Default::default()
    };
    widget(element::Type::Slider(slider), width, None, set_value)
}

#[expect(
    clippy::too_many_arguments,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, help, disabled, label_visibility, width, set_value, value,
    query_param_key = None, ignore_rerun = false
))]
fn color_picker(
    id: String,
    label: String,
    form_id: String,
    default: String,
    help: String,
    disabled: bool,
    label_visibility: i32,
    width: Size,
    set_value: bool,
    value: String,
    query_param_key: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let color_picker = ColorPicker {
        blitnoi_validation_error: None,
        query_param_key,
        id,
        label,
        default,
        help,
        form_id,
        value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        ignore_rerun,
    };
    widget(
        element::Type::ColorPicker(color_picker),
        width,
        None,
        set_value,
    )
}

/// An `st.time_input`: times travel as "HH:MM", or "HH:MM:SS" for a step
/// that is not whole minutes.
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments Python passes"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, help, disabled, label_visibility, step, format, width,
    set_value, value, query_param_key = None, ignore_rerun = false, required = false
))]
fn time_input(
    id: String,
    label: String,
    form_id: String,
    default: Option<String>,
    help: String,
    disabled: bool,
    label_visibility: i32,
    step: i64,
    format: String,
    width: Size,
    set_value: bool,
    value: Option<String>,
    query_param_key: Option<String>,
    ignore_rerun: bool,
    required: bool,
) -> Delta {
    let time_input = TimeInput {
        blitnoi_validation_error: None,
        required,
        ignore_rerun,
        query_param_key,
        id,
        label,
        default,
        help,
        form_id,
        value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        step,
        format: Some(format),
    };
    widget(element::Type::TimeInput(time_input), width, None, set_value)
}

/// An `st.date_input`: dates travel as "YYYY-MM-DD".
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the flags are the keyword arguments of the Streamlit command"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, default, min, max, is_range, help, disabled, label_visibility,
    format, width, set_value, value, query_param_key = None, ignore_rerun = false,
    required = false, availability_mode = 0, filter_dates = Vec::new(),
    filter_weekdays = Vec::new(), quick_select_mode = 0, quick_select_options = Vec::new()
))]
fn date_input(
    id: String,
    label: String,
    form_id: String,
    default: Vec<String>,
    min: String,
    max: String,
    is_range: bool,
    help: String,
    disabled: bool,
    label_visibility: i32,
    format: String,
    width: Size,
    set_value: bool,
    value: Vec<String>,
    query_param_key: Option<String>,
    ignore_rerun: bool,
    required: bool,
    availability_mode: i32,
    filter_dates: Vec<String>,
    filter_weekdays: Vec<i32>,
    quick_select_mode: i32,
    quick_select_options: Vec<(String, Vec<String>)>,
) -> Delta {
    let date_input = DateInput {
        availability_mode,
        filter_dates,
        filter_weekdays,
        quick_select_mode,
        quick_select_options: quick_select_options
            .into_iter()
            .map(|(option, dates)| QuickSelectOption {
                label: option,
                dates,
            })
            .collect(),
        blitnoi_validation_error: None,
        required,
        ignore_rerun,
        query_param_key,
        id,
        label,
        default,
        min,
        max,
        is_range,
        help,
        form_id,
        value,
        set_value,
        disabled,
        label_visibility: self::label_visibility(label_visibility),
        format,
    };
    widget(element::Type::DateInput(date_input), width, None, set_value)
}

/// An `st.pills` or `st.segmented_control`. Each option is its label and,
/// if the label starts with one, its icon.
#[expect(
    clippy::too_many_arguments,
    clippy::fn_params_excessive_bools,
    reason = "the parameters are the keyword arguments Python passes, flags included"
)]
#[pyfunction]
#[pyo3(signature = (
    id, label, *, form_id, options, default, disabled, click_mode, style, label_visibility,
    help, required, wrap, width, size, set_value, raw_values, query_param_key = None, ignore_rerun = false
))]
fn button_group(
    id: String,
    label: String,
    form_id: String,
    options: Vec<(String, Option<String>)>,
    default: Vec<u32>,
    disabled: bool,
    click_mode: i32,
    style: i32,
    label_visibility: i32,
    help: Option<String>,
    required: bool,
    wrap: Option<bool>,
    width: Size,
    size: i32,
    set_value: bool,
    raw_values: Vec<String>,
    query_param_key: Option<String>,
    ignore_rerun: bool,
) -> Delta {
    let options = options
        .into_iter()
        .map(|(content, content_icon)| ButtonGroupOption {
            content,
            content_icon,
        })
        .collect();
    let button_group = ButtonGroup {
        blitnoi_validation_error: None,
        query_param_key,
        id,
        options,
        default,
        disabled,
        click_mode,
        form_id,
        set_value,
        style,
        label,
        label_visibility: self::label_visibility(label_visibility),
        help,
        raw_values,
        required,
        wrap,
        ignore_rerun,
        size,
    };
    widget(
        element::Type::ButtonGroup(button_group),
        width,
        None,
        set_value,
    )
}

/// Gives a widget's element Blitnoï's fields of form validation, for the
/// patched frontend (`docs/specs/speci_issue_7165.md`, option B): the message
/// the widget shows since its form's last submission, and the message of its
/// `required` for the widgets whose `required` is not Streamlit's; gives an
/// error alert the ID of the widget whose error it shows.
#[pyfunction]
#[pyo3(signature = (delta, *, validation_error=None, required=None, describes=None))]
fn set_form_rules(
    mut delta: PyRefMut<'_, Delta>,
    validation_error: Option<String>,
    required: Option<String>,
    describes: Option<String>,
) -> PyResult<()> {
    let element = delta
        .element_mut()
        .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("not an element"))?;
    // Sets the fields a widget has: every one the error, those that can be
    // empty the requirement.
    macro_rules! set {
        ($widget:expr) => {{
            $widget.blitnoi_validation_error = validation_error;
        }};
        ($widget:expr, required) => {{
            $widget.blitnoi_validation_error = validation_error;
            $widget.blitnoi_required = required;
        }};
    }
    match &mut element.r#type {
        Some(element::Type::AudioInput(widget)) => set!(widget, required),
        Some(element::Type::ButtonGroup(widget)) => set!(widget),
        Some(element::Type::CameraInput(widget)) => set!(widget, required),
        Some(element::Type::Checkbox(widget)) => set!(widget, required),
        Some(element::Type::ColorPicker(widget)) => set!(widget),
        Some(element::Type::DateInput(widget)) => set!(widget),
        Some(element::Type::DateTimeInput(widget)) => set!(widget),
        Some(element::Type::Feedback(widget)) => set!(widget, required),
        Some(element::Type::FileUploader(widget)) => set!(widget, required),
        Some(element::Type::Multiselect(widget)) => set!(widget, required),
        Some(element::Type::NumberInput(widget)) => set!(widget),
        Some(element::Type::Radio(widget)) => set!(widget, required),
        Some(element::Type::Selectbox(widget)) => set!(widget),
        Some(element::Type::Slider(widget)) => set!(widget),
        Some(element::Type::TextArea(widget)) => set!(widget),
        Some(element::Type::TextInput(widget)) => set!(widget),
        Some(element::Type::TimeInput(widget)) => set!(widget),
        Some(element::Type::Alert(alert)) => alert.blitnoi_describes = describes,
        _ => {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "this element takes no rule of a form",
            ));
        }
    }
    Ok(())
}

/// Marks a widget's element to take the keyboard focus when it appears on
/// the page, for the patched frontend (`docs/specs/speci_issue_3899.md`,
/// FR-2): Blitnoï's `focus`. Without it, the element is Streamlit's.
#[pyfunction]
fn set_focus(mut delta: PyRefMut<'_, Delta>) -> PyResult<()> {
    let element = delta
        .element_mut()
        .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("not an element"))?;
    element.blitnoi_focus = Some(true);
    Ok(())
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(set_form_rules, m)?)?;
    m.add_function(wrap_pyfunction!(set_focus, m)?)?;
    m.add_function(wrap_pyfunction!(button, m)?)?;
    m.add_function(wrap_pyfunction!(download_button, m)?)?;
    m.add_function(wrap_pyfunction!(chat_input, m)?)?;
    m.add_function(wrap_pyfunction!(page_link, m)?)?;
    m.add_function(wrap_pyfunction!(link_button, m)?)?;
    m.add_function(wrap_pyfunction!(menu_button, m)?)?;
    m.add_function(wrap_pyfunction!(feedback, m)?)?;
    m.add_function(wrap_pyfunction!(pagination, m)?)?;
    m.add_function(wrap_pyfunction!(audio_input, m)?)?;
    m.add_function(wrap_pyfunction!(camera_input, m)?)?;
    m.add_function(wrap_pyfunction!(date_time_input, m)?)?;
    m.add_function(wrap_pyfunction!(file_uploader, m)?)?;
    m.add_function(wrap_pyfunction!(checkbox, m)?)?;
    m.add_function(wrap_pyfunction!(slider, m)?)?;
    m.add_function(wrap_pyfunction!(text_input, m)?)?;
    m.add_function(wrap_pyfunction!(text_area, m)?)?;
    m.add_function(wrap_pyfunction!(number_input, m)?)?;
    m.add_function(wrap_pyfunction!(selectbox, m)?)?;
    m.add_function(wrap_pyfunction!(radio, m)?)?;
    m.add_function(wrap_pyfunction!(multiselect, m)?)?;
    m.add_function(wrap_pyfunction!(select_slider, m)?)?;
    m.add_function(wrap_pyfunction!(color_picker, m)?)?;
    m.add_function(wrap_pyfunction!(time_input, m)?)?;
    m.add_function(wrap_pyfunction!(date_input, m)?)?;
    m.add_function(wrap_pyfunction!(button_group, m)?)?;
    Ok(())
}
