# Blitnoï's protobuf fields

The fields Blitnoï adds to Streamlit's messages, for the patched frontend
(docs/specs/extensions_policy.md, §5, Tier 3). Each `.proto` file here
mirrors a Streamlit message; build.rs adds its fields to that message.

- Numbers are in 1000–1999: far above Streamlit's, and outside protobuf's
  reserved 19000–19999. Within a message, a number is never reused, even
  once its field is gone (§ Retired). The same meaning takes the same
  number in every message: 1005 is a validation error, 1006 a `required`.
- A field joins no Streamlit `oneof`.
- build.rs refuses a field that the first table does not list.

| Number | Message | Field | Specification |
|---|---|---|---|
| 1001 | Dataframe | blitnoi_sparsify | [5370](../../../../docs/specs/speci_issue_5370.md) |
| 1002 | ForwardMsg | blitnoi_texts | [1353](../../../../docs/specs/speci_issue_1353.md) |
| 1003 | BackMsg | blitnoi_client_storage | [5105](../../../../docs/specs/speci_issue_5105.md) |
| 1003 | ForwardMsg | blitnoi_client_storage | [5105](../../../../docs/specs/speci_issue_5105.md) |
| 1004 | Block | blitnoi_form_clear | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | AudioInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | AudioInput | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | ButtonGroup | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | CameraInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | CameraInput | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | Checkbox | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | Checkbox | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | ColorPicker | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | DateInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | DateTimeInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | Feedback | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | Feedback | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | FileUploader | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | FileUploader | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | MultiSelect | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | MultiSelect | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | NumberInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | Radio | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1006 | Radio | blitnoi_required | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | Selectbox | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | Slider | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | TextArea | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | TextInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1005 | TimeInput | blitnoi_validation_error | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1007 | Block | blitnoi_form_focus | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1008 | Alert | blitnoi_describes | [7165](../../../../docs/specs/speci_issue_7165.md) |
| 1009 | EnvironmentInfo | blitnoi_version | [Policy, P-4](../../../../docs/specs/extensions_policy.md) |
| 1010 | Element | blitnoi_focus | [3899](../../../../docs/specs/speci_issue_3899.md) |
| 1011 | DataframeChunkRequestPayload | blitnoi_columns | [Session protocol, S-30](../../../../docs/specs/session_protocol.md) |
| 1012 | Button | blitnoi_skip_validation | [7165](../../../../docs/specs/speci_issue_7165.md) |

## Retired

Fields Streamlit took over: their numbers stay unused in their messages.

| Number | Message | Field | Since | Replaced by |
|---|---|---|---|---|
| 1000 | Dataframe | blitnoi_alt_text | 1.65 | `alt` |
| 1000 | DeckGlJsonChart | blitnoi_alt_text | 1.65 | `alt` |
| 1000 | GraphVizChart | blitnoi_alt_text | 1.65 | `alt` |
| 1000 | Image | blitnoi_alt_text | 1.65 | `alt` |
| 1000 | PlotlyChart | blitnoi_alt_text | 1.65 | `alt` |
| 1000 | Table | blitnoi_alt_text | 1.65 | `alt` |
| 1006 | NumberInput | blitnoi_required | 1.65 | `required` |
| 1006 | DateInput | blitnoi_required | 1.67 | `required` |
| 1006 | DateTimeInput | blitnoi_required | 1.67 | `required` |
| 1006 | Selectbox | blitnoi_required | 1.67 | `required` |
| 1006 | TextArea | blitnoi_required | 1.67 | `required` |
| 1006 | TimeInput | blitnoi_required | 1.67 | `required` |
| 1006 | TextInput | blitnoi_required | 1.65 | `required` |
