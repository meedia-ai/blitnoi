// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
//! Persistent widget assignments represented independently of one-shot effects.
use blitnoi_proto::{Element, WidgetState, WidgetStates, element::Type, widget_state::Value};
use prost::Message as _;

use crate::to_usize;

/// Wire length alone undercounts empty repeated messages and packed integers.
/// Include container capacity before admitting a captured event snapshot.
pub(crate) fn retained_bytes(states: &WidgetStates) -> usize {
    states
        .encoded_len()
        .saturating_add(states.widgets.capacity().saturating_mul(256))
        .saturating_add(
            states
                .widgets
                .iter()
                .map(|state| match state.value.as_ref() {
                    Some(Value::StringArrayValue(value)) => {
                        value.data.capacity().saturating_mul(32)
                    }
                    Some(Value::IntArrayValue(value)) => value.data.capacity().saturating_mul(8),
                    Some(Value::DoubleArrayValue(value)) => value.data.capacity().saturating_mul(8),
                    Some(Value::FileUploaderStateValue(value)) => {
                        value.uploaded_file_info.capacity().saturating_mul(256)
                    }
                    Some(Value::ChatInputValue(value)) => {
                        value.file_uploader_state.as_ref().map_or(512, |files| {
                            files
                                .uploaded_file_info
                                .capacity()
                                .saturating_mul(256)
                                .saturating_add(512)
                        })
                    }
                    _ => 0,
                })
                .sum::<usize>(),
        )
}

pub(crate) fn clear_triggers(states: &mut WidgetStates) {
    states.widgets.retain(|state| {
        !matches!(
            state.value,
            Some(
                Value::TriggerValue(_)
                    | Value::StringTriggerValue(_)
                    | Value::ChatInputValue(_)
                    | Value::JsonTriggerValue(_)
            )
        )
    });
}

/// Only explicit assignments overwrite a value captured in a command. Defaults
/// remain in the element and are used by newly mounted, unassigned widgets.
#[expect(
    clippy::too_many_lines,
    reason = "the match names every element type, so a new one asks for a decision"
)]
#[expect(
    clippy::as_conversions,
    clippy::cast_possible_truncation,
    reason = "an integer input's value is a whole number; `as` saturates one beyond i64"
)]
pub(crate) fn assignment(element: &Element) -> Option<WidgetState> {
    macro_rules! scalar {
        ($value:expr, $variant:ident) => {{
            let value = $value;
            if !value.set_value {
                return None;
            }
            (value.id.clone(), Some(Value::$variant(value.value.clone())))
        }};
    }
    macro_rules! optional {
        ($value:expr, $variant:ident) => {{
            let value = $value;
            if !value.set_value {
                return None;
            }
            (value.id.clone(), value.value.clone().map(Value::$variant))
        }};
    }
    macro_rules! strings {
        ($value:expr, $field:ident) => {{
            let value = $value;
            if !value.set_value {
                return None;
            }
            (
                value.id.clone(),
                Some(Value::StringArrayValue(blitnoi_proto::StringArray {
                    data: value.$field.clone(),
                })),
            )
        }};
    }
    let (id, value) = match element.r#type.as_ref()? {
        Type::TextInput(value) => optional!(value, StringValue),
        Type::TextArea(value) => optional!(value, StringValue),
        Type::TimeInput(value) => optional!(value, StringValue),
        Type::ColorPicker(value) => scalar!(value, StringValue),
        Type::Checkbox(value) => scalar!(value, BoolValue),
        Type::DateInput(value) => strings!(value, value),
        Type::DateTimeInput(value) => strings!(value, value),
        Type::Multiselect(value) => strings!(value, raw_values),
        Type::ButtonGroup(value) => strings!(value, raw_values),
        Type::Selectbox(value) if value.set_value => (
            value.id.clone(),
            value.raw_value.clone().map(Value::StringValue),
        ),
        Type::Radio(value) if value.set_value => (
            value.id.clone(),
            value.raw_value.clone().map(Value::StringValue),
        ),
        Type::NumberInput(value) if value.set_value => (
            value.id.clone(),
            value.value.map(|number| {
                if value.data_type == 0 {
                    Value::IntValue(number as i64)
                } else {
                    Value::DoubleValue(number)
                }
            }),
        ),
        Type::Slider(value) if value.set_value => (
            value.id.clone(),
            Some(if value.r#type == 2 {
                Value::StringArrayValue(blitnoi_proto::StringArray {
                    data: value.raw_value.clone(),
                })
            } else {
                Value::DoubleArrayValue(blitnoi_proto::DoubleArray {
                    data: value.value.clone(),
                })
            }),
        ),
        Type::Pagination(value) if value.set_value => (
            value.id.clone(),
            Some(Value::IntValue(i64::from(value.value.max(1)))),
        ),
        Type::Feedback(value) if value.set_value => (
            value.id.clone(),
            value.value.map(|number| Value::IntValue(i64::from(number))),
        ),
        // Chat input is transient and must never become a replayed submission.
        Type::Alert(_)
        | Type::Dataframe(_)
        | Type::Table(_)
        | Type::VegaLiteChart(_)
        | Type::Audio(_)
        | Type::AudioInput(_)
        | Type::Balloons(_)
        | Type::BidiComponent(_)
        | Type::Button(_)
        | Type::DownloadButton(_)
        | Type::CameraInput(_)
        | Type::ChatInput(_)
        | Type::ComponentInstance(_)
        | Type::DeckGlJsonChart(_)
        | Type::HelpInfo(_)
        | Type::Empty(_)
        | Type::Exception(_)
        | Type::Favicon(_)
        | Type::Feedback(_)
        | Type::FileUploader(_)
        | Type::GraphvizChart(_)
        | Type::Html(_)
        | Type::Iframe(_)
        | Type::Imgs(_)
        | Type::Json(_)
        | Type::LinkButton(_)
        | Type::Markdown(_)
        | Type::Metric(_)
        | Type::NumberInput(_)
        | Type::PageLink(_)
        | Type::PlotlyChart(_)
        | Type::Progress(_)
        | Type::Radio(_)
        | Type::Selectbox(_)
        | Type::Skeleton(_)
        | Type::Slider(_)
        | Type::Snow(_)
        | Type::Space(_)
        | Type::Spinner(_)
        | Type::Text(_)
        | Type::Toast(_)
        | Type::Video(_)
        | Type::Heading(_)
        | Type::Code(_)
        | Type::MenuButton(_)
        | Type::Pagination(_)
        | Type::EchartsChart(_) => return None,
    };
    if id.is_empty() {
        return None;
    }
    Some(WidgetState { id, value })
}

/// The stable widget IDs whose callbacks/deserializers the current render run
/// registered. Block CSS IDs are deliberately excluded.
pub(crate) fn element_id(element: &Element) -> Option<&str> {
    macro_rules! ids { ($($variant:ident),* $(,)?) => { match element.r#type.as_ref()? {
        $(Type::$variant(value) => Some(value.id.as_str()).filter(|id| !id.is_empty()),)*
        _ => None,
    } }; }
    ids!(
        AudioInput,
        BidiComponent,
        Button,
        ButtonGroup,
        DownloadButton,
        CameraInput,
        ChatInput,
        Checkbox,
        ColorPicker,
        ComponentInstance,
        DateInput,
        DateTimeInput,
        DeckGlJsonChart,
        Feedback,
        FileUploader,
        Multiselect,
        NumberInput,
        PlotlyChart,
        Radio,
        Selectbox,
        Slider,
        TextArea,
        TextInput,
        TimeInput,
        MenuButton,
        Pagination,
        Dataframe,
        VegaLiteChart,
        EchartsChart
    )
}

pub(crate) fn block_id(block: &blitnoi_proto::Block) -> Option<&str> {
    use blitnoi_proto::block::Type;
    match block.r#type.as_ref()? {
        Type::Expandable(value) => value.id.as_deref(),
        Type::Popover(value) => value.id.as_deref(),
        Type::TabContainer(value) => value.id.as_deref(),
        Type::Dialog(value) => Some(value.id.as_str()).filter(|id| !id.is_empty()),
        Type::Vertical(_)
        | Type::Horizontal(_)
        | Type::Column(_)
        | Type::Form(_)
        | Type::Tab(_)
        | Type::ChatMessage(_)
        | Type::FlexContainer(_)
        | Type::GridContainer(_)
        | Type::Card(_)
        | Type::Transparent(_) => None,
    }
}

/// Defaults seed a new widget and restore a cleared form; they never replace a
/// captured value on an ordinary rerun.
#[expect(
    clippy::too_many_lines,
    reason = "the match names every element type, so a new one asks for a decision"
)]
#[expect(
    clippy::as_conversions,
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "a slider's default is an option index: `as` saturates, and `get` refuses an index out of range"
)]
pub(crate) fn initial(element: &Element) -> Option<WidgetState> {
    let (id, value) = match element.r#type.as_ref()? {
        Type::TextInput(value) => (&value.id, value.default.clone().map(Value::StringValue)),
        Type::TextArea(value) => (&value.id, value.default.clone().map(Value::StringValue)),
        Type::TimeInput(value) => (&value.id, value.default.clone().map(Value::StringValue)),
        Type::NumberInput(value) => (
            &value.id,
            value.default.map(|number| {
                if value.data_type == 0 {
                    Value::IntValue(number as i64)
                } else {
                    Value::DoubleValue(number)
                }
            }),
        ),
        Type::ColorPicker(value) => (&value.id, Some(Value::StringValue(value.default.clone()))),
        Type::Checkbox(value) => (&value.id, Some(Value::BoolValue(value.default))),
        Type::DateInput(value) => (
            &value.id,
            Some(Value::StringArrayValue(blitnoi_proto::StringArray {
                data: value.default.clone(),
            })),
        ),
        Type::DateTimeInput(value) => (
            &value.id,
            Some(Value::StringArrayValue(blitnoi_proto::StringArray {
                data: value.default.clone(),
            })),
        ),
        Type::Pagination(value) => (
            &value.id,
            Some(Value::IntValue(i64::from(value.default.max(1)))),
        ),
        Type::Feedback(value) => (
            &value.id,
            value
                .default
                .map(|number| Value::IntValue(i64::from(number))),
        ),
        Type::Selectbox(value) => (
            &value.id,
            value
                .default
                .and_then(|i| usize::try_from(i).ok())
                .and_then(|i| value.options.get(i))
                .cloned()
                .map(Value::StringValue),
        ),
        Type::Radio(value) => (
            &value.id,
            value
                .default
                .and_then(|i| usize::try_from(i).ok())
                .and_then(|i| value.options.get(i))
                .cloned()
                .map(Value::StringValue),
        ),
        Type::Multiselect(value) => (
            &value.id,
            Some(Value::StringArrayValue(blitnoi_proto::StringArray {
                data: value
                    .default
                    .iter()
                    .filter_map(|i| {
                        usize::try_from(*i)
                            .ok()
                            .and_then(|i| value.options.get(i))
                            .cloned()
                    })
                    .collect(),
            })),
        ),
        Type::ButtonGroup(value) => (
            &value.id,
            Some(Value::StringArrayValue(blitnoi_proto::StringArray {
                data: value
                    .default
                    .iter()
                    .filter_map(|i| {
                        value
                            .options
                            .get(to_usize(*i))
                            .map(|option| option.content.clone())
                    })
                    .collect(),
            })),
        ),
        Type::Slider(value) => (
            &value.id,
            Some(if value.r#type == 2 {
                Value::StringArrayValue(blitnoi_proto::StringArray {
                    data: value
                        .default
                        .iter()
                        .map(|i| value.options.get(*i as usize).cloned().unwrap_or_default())
                        .collect(),
                })
            } else {
                Value::DoubleArrayValue(blitnoi_proto::DoubleArray {
                    data: value.default.clone(),
                })
            }),
        ),
        Type::Alert(_)
        | Type::Dataframe(_)
        | Type::Table(_)
        | Type::VegaLiteChart(_)
        | Type::Audio(_)
        | Type::AudioInput(_)
        | Type::Balloons(_)
        | Type::BidiComponent(_)
        | Type::Button(_)
        | Type::DownloadButton(_)
        | Type::CameraInput(_)
        | Type::ChatInput(_)
        | Type::ComponentInstance(_)
        | Type::DeckGlJsonChart(_)
        | Type::HelpInfo(_)
        | Type::Empty(_)
        | Type::Exception(_)
        | Type::Favicon(_)
        | Type::FileUploader(_)
        | Type::GraphvizChart(_)
        | Type::Html(_)
        | Type::Iframe(_)
        | Type::Imgs(_)
        | Type::Json(_)
        | Type::LinkButton(_)
        | Type::Markdown(_)
        | Type::Metric(_)
        | Type::PageLink(_)
        | Type::PlotlyChart(_)
        | Type::Progress(_)
        | Type::Skeleton(_)
        | Type::Snow(_)
        | Type::Space(_)
        | Type::Spinner(_)
        | Type::Text(_)
        | Type::Toast(_)
        | Type::Video(_)
        | Type::Heading(_)
        | Type::Code(_)
        | Type::MenuButton(_)
        | Type::EchartsChart(_) => return None,
    };
    if id.is_empty() {
        return None;
    }
    Some(WidgetState {
        id: id.clone(),
        value,
    })
}

pub(crate) fn form_id(element: &Element) -> Option<&str> {
    macro_rules! ids { ($($variant:ident),* $(,)?) => { match element.r#type.as_ref()? {
        $(Type::$variant(value) => Some(value.form_id.as_str()).filter(|id| !id.is_empty()),)*
        _ => None,
    } }; }
    ids!(
        AudioInput,
        BidiComponent,
        Button,
        ButtonGroup,
        DownloadButton,
        CameraInput,
        Checkbox,
        ColorPicker,
        ComponentInstance,
        DateInput,
        DateTimeInput,
        DeckGlJsonChart,
        Feedback,
        FileUploader,
        Multiselect,
        NumberInput,
        PlotlyChart,
        Radio,
        Selectbox,
        Slider,
        TextArea,
        TextInput,
        TimeInput,
        Pagination,
        Dataframe,
        VegaLiteChart
    )
}
