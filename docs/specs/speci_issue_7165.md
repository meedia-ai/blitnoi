# Functional specification: required fields and validation in forms

| | |
|---|---|
| Source request | [streamlit/streamlit#7165](https://github.com/streamlit/streamlit/issues/7165), "Add form validation to make form fields required" |
| Related requests | [#3684](https://github.com/streamlit/streamlit/issues/3684) (`form.clear()`, open), [#4367](https://github.com/streamlit/streamlit/issues/4367) (keep the input when `clear_on_submit=True` and the input is wrong, closed as a duplicate of #3684), [#7822](https://github.com/streamlit/streamlit/issues/7822) (a disabled submit button bypassed by Enter, fixed), [#5498](https://github.com/streamlit/streamlit/issues/5498) (submitted data passed to the submit callback, open); Streamlit work: PR [#15714](https://github.com/streamlit/streamlit/pull/15714) (client-side `validate` on `st.text_input`, merged), PR [#15926](https://github.com/streamlit/streamlit/pull/15926) (inline error for an out-of-range `st.number_input`, merged), PR [#16303](https://github.com/streamlit/streamlit/pull/16303) (server-side `validate` callable on `st.text_input`, open), issue [#13497](https://github.com/streamlit/streamlit/issues/13497) (`required` on `st.text_input`, planned) |
| Status | **Delivered** ([Extensions](../extensions/form-validation.md)): steps 1 and 3 of §7.5 on 2026-09-16; steps 2, 4 and 5 on 2026-09-18, clear on success, the required marker and option B, through the patched bundle. §10 records how the delivery reads the open points, and where it departs from §7; §11, how `required` on st.text_input and st.number_input became Streamlit's with 1.65, and on st.text_area, st.selectbox and the date and time inputs with 1.67 |
| Date | 2026-09-12, updated 2026-09-14 (Streamlit's progress, C-6) |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

App developers need forms that **refuse a submission** when a field is
missing or invalid, **say which field is wrong and why**, and **keep what the
user typed** until the submission succeeds. Streamlit 1.63 has no such thing
for most widgets. The developer has to check the values after the
submission, when it is too late:

- the submit button has already returned `True` and its `on_click` has
  already run;
- with `clear_on_submit=True`, the browser has already emptied the form, so
  the user must type everything again.

Blitnoï adds three optional, keyword-only parameters:

- `required` on the input widgets that can be empty;
- `validator` on every input widget that can be in a form, and on `st.form`
  itself, for rules across several fields;
- `skip_validation` on `st.form_submit_button`, for "Cancel" or "Save draft"
  buttons.

The rules run **on the server** when the form is submitted, before any
callback. If a rule fails, the submission is refused:

- the submit button returns `False` and its callback is not called;
- nothing is cleared;
- an error message appears under each field in error, and a summary near
  the submit button.

A form without these parameters behaves exactly as on Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

- 144 👍 on the opening post (bararan, 2023-08-12) as of 2026-09-12. It is
  the most supported open request on `st.form`: the next are #3684
  `form.clear()` with 25 reactions and #5498 with 6.
- The author's point is not the missing check itself, since a check after
  submission is easy to write. It is that such a check comes too late:
  - with `clear_on_submit=True`, a wrong submission erases the fields the
    user filled correctly;
  - with `clear_on_submit=False`, a correct submission leaves the old values
    in the form.

  The author wants the form cleared **only when the submission succeeds**.
  Their workaround gives up `st.form` entirely: widgets with keys, a plain
  `st.button`, and an `on_click` that resets the keys only when every
  required field is filled. They call this "way too much work for a simple
  form validation, which is pretty fundamental feature built into any web
  framework". They propose "a `required` property to form input fields".
- A Streamlit maintainer (jrieke, 2023-09-07, 38 reactions, the most
  endorsed comment) wrote: "Yup, that's something we want to have as a built-in
  feature in the future. Definitely for forms, maybe also for certain widgets
  in general. No concrete timeline yet". As of 2026-09-14 nothing has shipped
  apart from the client-side `validate` rule of `st.text_input` (§2.4).
  PR #16303, open, would give that `validate` a server-side callable
  (C-6).
- The community workaround (CHerSun, 2023-08-25 and 2023-08-27, with a gist
  and screenshots):
  - on submission, validate and store a dict of field-to-message in
    `st.session_state`;
  - call `st.rerun()`;
  - on the next run, show each message with `st.warning` right under its
    field.

  They mention the `validators` and `pydantic` packages for the rules
  themselves. lucasrodes asked how to "allocate space to show the error
  under the field", which shows that per-field placement is the hard part.
- A second maintainer (sfc-gh-jcarroll, 2024-05-10) pointed to
  `st.fragment` as a way to build "dynamic validation in a form and only
  allow / run the submit once the conditions are met", while agreeing that
  built-in support would be "EVEN BETTER". The example drops `st.form` too.
- In the related #4367, a user describes the same need: "When the user enters
  data into a form and something is wrong, the user expects an error message
  while the current input is not changed". They propose `form.prevent_clear()`.
  mknd7 adds that `clear_on_submit=True` with `prevent_clear()`, or
  `clear_on_submit=False` with `clear()`, would both do, and that "neither is
  possible right now". It was closed as a duplicate of #3684 (`form.clear()`,
  25 reactions, still open).
- #7822 (9 reactions) shows that developers already try to gate submission
  with `disabled=` on the submit button, and that Enter bypassed it before a
  fix. That fix is in 1.63 (§2.4).

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **End user who fills in a form** | Know before submitting which fields are required. After a wrong submission, see what is wrong next to the field, fix only that, and keep everything else. |
| **End user with a screen reader or keyboard** | Hear that the submission failed, and hear each error message. Errors must not be shown by color alone. |
| **App developer** (internal tools, data entry, surveys, admin forms) | Declare "required" and simple rules next to each widget. Get a `True` from the submit button only for valid data. Get a clear-on-success form without rewriting it around session state. Get a check that browser tricks cannot bypass. |
| **QA / test author** | Assert in `AppTest` that a submission with a missing field is refused, and which message is shown. |

### 2.3 Needs derived from the discussion

- **N1. Required fields.** A field can be marked required. A submission
  with the field empty is refused. The user sees that the field is required
  before submitting.
- **N2. Custom rules with custom messages.** Format, range and business
  rules, for example "Age must be 18 or more." or "This username is taken.",
  are written in Python, next to the widget, with the developer's own
  message.
- **N3. Rules across fields.** Some rules involve several fields: the end
  date after the start date, two matching passwords, at least one contact
  method.
- **N4. The error is shown next to the field.** Each message appears next to
  its field, and a summary tells the user that the form was not submitted.
  This is what CHerSun builds by hand.
- **N5. A refused submission is not a submission.** The app's "on submit"
  code must not run: `st.form_submit_button` returns `False` and its
  `on_click` is not called. The developer's `if submitted:` block then stays
  correct without extra checks.
- **N6. The input is kept until the submission succeeds.** With
  `clear_on_submit=True`, the form is cleared only after a valid submission
  (the core of the opening post and of #4367).
- **N7. Some buttons skip validation.** "Cancel", "Reset" or "Save draft" must
  submit without triggering the rules, like HTML's `formnovalidate`.
- **N8. Accessible errors.** Error text is text, not color. It is announced
  by screen readers when it appears.
- **N9. Checks the user cannot bypass.** The rules run on the server, so
  editing the page in the browser does not skip them. Streamlit's own
  documentation warns that `st.text_input`'s `validate` "runs in the user's
  browser and can be bypassed".
- **N10. Testable.** `AppTest` exposes the rules and the errors.

Interpretations considered and **rejected**:

- **"Disable the submit button until the form is valid."** This is not
  possible for a form. The browser keeps a form's values until submission,
  so the server does not know them earlier. This batching is the reason
  forms exist. Computing `disabled=` from the previous run's values is always
  one submission late. Outside forms, developers can already write
  `st.button(..., disabled=not valid)`. See §7.2.
- **"Validate in the browser, like HTML's `required`."** This is not
  possible with Streamlit's unchanged frontend, except for the regex rule of
  `st.text_input`, which ignores empty values (§2.4). Browser checks can
  also be bypassed (N9). A browser layer can only be a later addition on top
  of the server checks (§7.4, option B, a Tier 3 patch set under the
  extensions policy).
- **"Use `st.fragment` or plain widgets instead of a form."** This is the
  workaround the issue asks to make unnecessary, not an answer to it.
- **"`form.prevent_clear()` / `form.clear()`."** This imperative API (#3684,
  #4367) meets N6 only for developers who write the checks themselves, and
  it does not meet N1, N4 or N5. It is a separate request (§9, Q7). The
  declarative rules of this specification cover the common case.
- **"Give `required=True` the new meaning on `st.pills` and
  `st.segmented_control`."** Those commands already have a `required`
  parameter in Streamlit 1.63, with another meaning: "users cannot deselect
  an option once one is selected". Changing it would change what valid
  Streamlit scripts do. See FR-1 and §9, Q2.

### 2.4 What Streamlit 1.63 does today

Verified in the installed sources (`.venv/.../streamlit`), in the vendored
protobufs, and in the frontend bundle that Blitnoï serves (`frontend/build`):

| Topic | Behavior in 1.63 | Where |
|---|---|---|
| Form submission | The browser keeps the values of a form's widgets as *pending* until a submit button is pressed or Enter is hit. Then it copies them into the committed widget states and sends one rerun request. The run sees the new values, and the pressed button returns `True`. | `WidgetStateManager.submitForm` in `index.*.js` |
| Browser-side checks at submission | `submitForm` first calls the form's *submit validators*. If one returns false, nothing is sent. Only `st.text_input` registers one, and only when it has a `validate` rule. | `addFormSubmitValidator` in `TextInput.*.js` |
| `st.text_input(validate=...)` | This is a client-side regex, as a `str` or a `(regex, message)` tuple. `type="email"` and `type="url"` have default rules. Validation runs on blur or Enter outside a form, and on submission inside one. **Empty values always pass.** When the value is invalid: the border and background turn red; an error icon shows the message in a tooltip; the `<input>` gets `aria-invalid` and `aria-describedby`; a visually hidden `role="alert"` span holds the message. The error appears only after the user acts: it cannot be triggered from the server. | `validate_regex` and `validate_message` in `TextInput.proto`; `TextInput.*.js`; Blitnoï implements it in `python/blitnoi/_widgets.py` |
| Other widgets | No validation parameter. No proto field carries an error state or an error message for a widget. | Vendored protos |
| `required` on `st.pills` and `st.segmented_control` | This already exists, with the meaning "a selected option cannot be deselected" (single-select only; multi-select raises). | `button_group.py`, `ButtonGroup.proto` field 16 |
| `clear_on_submit=True` | This is done **in the browser, at submission**, right after the values are sent: `formCleared` is emitted, and each widget resets its UI to its default. The reset value is written as a *pending* form value (`fromUser: true`), while the committed state keeps the submitted value. So a later rerun caused by something else still returns the submitted values, until the next submission. The server has no say in the clear. | `submitForm` and `createWidgetState` in `index.*.js`; `useBasicWidgetState.*.js` |
| A value pushed by the server (`set_value`) | The widget shows the value and writes it to the **committed** state (`fromUser: false`), not to the form's pending state. So a server push after a browser clear does not remove the pending default: at the next submission, the default of every field the user did not touch would overwrite the pushed value. | `useBasicWidgetState.*.js` |
| Disabled submit button | `disabled=True` blocks the click. Enter submits through the form's **first** submit button, and does nothing if that button is disabled. This fixes #7822. | `allowFormEnterToSubmit` in `index.*.js` |
| Callbacks in forms | Only `st.form_submit_button` can have one. It runs at the start of the submission's run, before the script, with the submitted values in `st.session_state`. | Streamlit `form.py`; Blitnoï `SessionState.on_script_will_rerun` in `python/blitnoi/_state.py` |
| Error element | `st.error` renders an `Alert` with `format=ERROR`. Its container has `role="alert"` (warnings too; info and success get `role="status"`). | `Alert.proto`; `ErrorElement.*.js` |
| Widget labels | Labels accept inline Markdown and the directives of `st.markdown`, such as colored text. | Label docstrings in `text_widgets.py` |

---

## 3. Goals and non-goals

### Goals

- **G1.** Let developers declare required fields and validation rules on
  form widgets and on forms, in Python, next to the code that creates them.
- **G2.** Refuse invalid submissions: no `True` from the submit button, no
  `on_click`, no clearing.
- **G3.** Show each error next to its field, plus a summary, with
  accessible semantics, and mark required fields before submission.
- **G4.** Clear a `clear_on_submit=True` form only after a successful
  submission.
- **G5.** Make every rule a server-side check that the browser cannot bypass.
- **G6.** Keep every valid Streamlit 1.63 script behaving and rendering
  exactly as on Streamlit.

### Non-goals

- Validating as the user types, or disabling the submit button until the
  form is valid (§2.3, §7.2).
- Browser-side checks beyond what Streamlit 1.63 already does for
  `st.text_input(validate=...)`. They are a possible later addition (§7.4).
- Validation of widgets outside `st.form` (§9, Q5).
- Validating the contents of `st.data_editor` (rows and cells), or custom
  components.
- An imperative `form.clear()` / `form.prevent_clear()` API (#3684). It is a
  separate request (§9, Q7).
- A library of ready-made rules (email, phone, IBAN). Developers can use
  their own functions, `validators` or `pydantic` inside a `validator`.
- Moving keyboard focus to the first field in error, in the first delivery.
  The unchanged frontend cannot do it (§7.3). It needs the Tier 3 patch set
  of §7.4, option B.

---

## 4. Functional requirements

### 4.1 API surface

**FR-1. `required`.** The widgets below accept a new keyword-only parameter,
`required: bool | str = False`. It comes after all existing parameters. The
table says when each widget counts as **empty**.

| Widget | Empty when the value is |
|---|---|
| `st.text_input`, `st.text_area` | `None`, `""`, or only whitespace |
| `st.number_input` | `None` |
| `st.selectbox`, `st.radio` | `None` |
| `st.multiselect` | `[]` |
| `st.date_input` | `None`; in range mode, `()` or a range with only its start chosen |
| `st.time_input`, `st.datetime_input` | `None` |
| `st.file_uploader` | `None`, or `[]` with `accept_multiple_files` |
| `st.camera_input`, `st.audio_input` | `None` |
| `st.feedback` | `None` |
| `st.checkbox`, `st.toggle` | `False` (a box that must be ticked, such as "I accept the terms") |

- `True` uses the default message: `This field is required.`
- A non-empty string makes the field required with that string as its
  message.
- `st.slider`, `st.select_slider` and `st.color_picker` always have a value,
  so they do not get `required`.
- **`st.pills` and `st.segmented_control` keep Streamlit's `required`
  unchanged** (§2.4). To make a choice mandatory there, the developer uses
  `validator` (FR-2).

**FR-2. `validator` on widgets.** Every widget of FR-1, plus `st.slider`,
`st.select_slider`, `st.color_picker`, `st.pills` and
`st.segmented_control`, accepts a new keyword-only parameter
`validator: Callable[[T], str | None] | None = None`.

- It is called with the value the widget returns (for example a `str`, a
  `date` or an `UploadedFile`).
- It returns `None` or `""` when the value is valid, and a non-empty message
  otherwise.
- On `st.text_input`, it is separate from Streamlit's `validate` (client-side
  regex), and both can be used together (FR-13).

**FR-3. `validator` on forms.** `st.form` accepts a new keyword-only
parameter, `validator: Callable[[], str | Mapping[str, str] | None] | None = None`,
for rules across fields.

- It takes no argument, and reads the submitted values from
  `st.session_state`, like a callback.
- It returns one of:
  - `None`, `""` or an empty mapping: the form is valid;
  - a string: a message for the form as a whole;
  - a mapping from **widget keys** to messages: each message is shown next to
    that widget.

**FR-4. `skip_validation`.** `st.form_submit_button` accepts a new
keyword-only parameter, `skip_validation: bool = False`. A submission made
with such a button runs no rule (FR-1 to FR-3).

The parameters are available on `st.*`, on containers and on form objects
(`form.text_input(...)`), like any other parameter.

All three are extension parameters under the extensions policy (A-1). They
are keyword-only, come after all of Streamlit's parameters, and have a
default that reproduces Streamlit exactly. Nothing is added under `bn.ext`,
and no top-level name is added to `st` (A-2). The names were checked against
Streamlit 1.63, its `develop` branch, and its open issues and pull requests
on 2026-09-12 (A-4). See §9, Q1.

```python
import datetime

import blitnoi as bn


def check_age(age: int | None) -> str | None:
    if age is not None and age < 18:
        return "You must be 18 or older."
    return None


def check_dates() -> dict[str, str] | None:
    if bn.session_state.end < bn.session_state.start:
        return {"end": "The end date must be after the start date."}
    return None


with bn.form("signup", clear_on_submit=True, validator=check_dates):
    name = bn.text_input("Name", required=True)
    email = bn.text_input("Email", type="email", required="Enter your email address.")
    age = bn.number_input("Age", value=None, step=1, validator=check_age)
    start = bn.date_input("Start", key="start")
    end = bn.date_input("End", key="end")
    terms = bn.checkbox("I accept the terms", required="You must accept the terms.")
    submitted = bn.form_submit_button("Sign up")
    bn.form_submit_button("Cancel", skip_validation=True)

if submitted:  # True only for a valid submission
    save(name, email, age, start, end)
```

### 4.2 When the rules run

**FR-5. Trigger.** The rules of a form run on the server when the form is
submitted:

- with any of its submit buttons that does not have `skip_validation=True`;
- or with Enter, which submits through the form's first submit button, and
  therefore follows that button's `skip_validation`.

**FR-6. Timing.** The rules run in the run the submission triggers:

- after the submitted values are applied to `st.session_state`;
- **before any callback**, including the submit button's `on_click`;
- before the script starts.

A form inside a fragment follows Streamlit's fragment rules: only the
fragment reruns.

**FR-7. Which rules.** The rules that apply are those declared in the run
that last rendered the form, as for callbacks.

- A widget that was not rendered in that run is not checked.
- Changing `required` or `validator` between runs takes effect for the next
  submission.

**FR-8. Order.**

1. For each widget of the form, in the order of the page:
   - if it is required and empty, its error is the `required` message;
   - otherwise, if it has a `validator` and is **not empty**, the validator
     runs. An empty, optional field is not checked, as with Streamlit's
     `validate`.
2. If no widget has an error, the form's `validator` runs.

A widget has at most one error: the first rule that fails.

**FR-9. Exceptions in rules.** An exception raised by a validator is handled
like an exception raised in an `on_click` callback: it is shown in the app.
The submission counts as refused, so the submit button returns `False` and
nothing is cleared.

### 4.3 Outcome of a submission

**FR-10. Valid submission** (or a `skip_validation` button): the behavior is
exactly Streamlit's.

- The pressed button returns `True`, and its `on_click` runs.
- Errors from a previous attempt disappear.
- With `clear_on_submit=True`, the form is cleared as described in FR-15.

**FR-11. Refused submission.**

- The run takes place, so that the errors can be shown. The script sees
  the submitted values: each widget returns what the user entered, which is
  also what the page shows.
- Every submit button of the form returns `False`. Their `on_click`
  callbacks are not called, and their keys in `st.session_state` are
  `False`.
- **Nothing is cleared**, whatever `clear_on_submit` says. Every field keeps
  the user's input.
- The errors are displayed (§4.4).

**FR-12. Lifetime of the errors.**

- Errors stay on display until the form's next submission, valid or not.
  Reruns caused by other widgets do not remove them, and do not run the
  rules again.
- Editing a field does not remove its error: the server does not see the
  edit before the next submission (§7.2).
- Errors disappear when the form is no longer rendered, or when the session
  changes page.

### 4.4 What the user sees

**FR-13. Error next to the field.** The message of a widget in error
appears **immediately after the widget**, in the same container. It is shown
the way `st.error` shows its message: an error alert with the same look and
`role="alert"`.

- It is plain text, never Markdown or HTML. This lets a message safely
  repeat the user's input.
- With `st.text_input(validate=...)`, Streamlit's client-side regex runs
  first, in the browser. An input that fails it is never submitted, so it
  never reaches `required` or `validator`, and the widget shows Streamlit's
  own in-field error.

**FR-14. Summary.** When a submission is refused, one error alert appears
immediately before the form's first submit button.

- If the form's `validator` returned a string, that string is the message.
- Otherwise the message is `This form was not submitted. Fix the 1 error in
  the form and submit again.` For several errors, it is `... Fix the <n>
  errors in the form ...`.
- When the first submit button sits in columns or a container opened right
  in the form, as `ok, cancel = st.columns(2)` puts it, the alert goes
  before that block instead, in the form itself: in a column, it would take
  the column's width. The block reached the browser before the button, so
  the run keeps a place before each block it opens right in a form that has
  a summary to show, an empty element that shows nothing, and the summary
  fills the place before the block that holds the button. A form without a
  summary keeps no place.
- With `blitnoi.i18n.translateBuiltins`, this message and the default
  message of `required=True`, `This field is required.`, are built-in texts
  in the context `blitnoi` (docs/specs/speci_issue_1353.md, FR-20), the
  summary as `This form was not submitted. Fix the {n} error in the form
  and submit again.` and its plural with `{n} errors`. The summary is
  written in the session's language when it shows.

**FR-15. Required marker.** A required widget shows a red asterisk after its
label (`Name *`) when its label is visible.

- The marker is added to the label that is displayed only. It does not
  change the label the app gets back, the ID, or `AppTest`'s `label`.
- The configuration option `blitnoi.forms.showRequiredMarker` (bool, default
  `true`) turns the marker off for the whole app, for example for developers
  who write "(required)" in their labels themselves.
  - In `config.toml` it is written `showRequiredMarker = false` in a
    `[blitnoi.forms]` table. It can also be set with the environment variable
    `STREAMLIT_BLITNOI_FORMS_SHOW_REQUIRED_MARKER` and the flag
    `--blitnoi.forms.showRequiredMarker` (extensions policy K-1, K-3).
  - It can be read with `st.get_option`. Like most of Streamlit's options,
    it is not scriptable: `st.set_option` raises Streamlit's
    `config-option-not-scriptable` error for it (K-4).
  - The default `true` satisfies K-4. The marker appears only on widgets
    that pass Blitnoï's `required`, so no Streamlit script can see it (P-2).

**FR-16. Accessibility.**

- Error messages are text, with the error icon and colors of `st.error`, so
  they do not rely on color alone.
- Their `role="alert"` makes screen readers announce them when they appear.
- Each message is placed right after its widget in the reading order.
- Required fields are marked in the visible label, which is also the
  widget's accessible name.
- With the unchanged frontend, the widgets themselves get no `aria-invalid`
  and no `aria-describedby`, and focus is not moved. `st.text_input`'s
  client-side `validate` is the exception, since Streamlit already provides
  it. See §7.3. Adding them is Tier 3 work (§7.4, option B).

### 4.5 `clear_on_submit` with rules

**FR-17. Clear on success only.** For a form with `clear_on_submit=True`
and at least one rule (FR-1 to FR-3):

- after a valid submission, including one made with a `skip_validation`
  button, the form's widgets return to their default values;
- after a refused submission, they keep the user's input (FR-11);
- the run the submission triggers sees the submitted values, as in
  Streamlit. The defaults show in the page once that run ends. From the next
  run on, the widgets return their defaults.

A form without rules clears exactly as in Streamlit, in the browser, at
submission, and Blitnoï sends its `Form.clear_on_submit` unchanged
(extensions policy P-2). `required=False`, `validator=None` and
`skip_validation` are not rules. So a form that passes only those, or that
has `skip_validation=True` buttons but no rule, is a form without rules.

### 4.6 Validation of the new parameters

**FR-18.** Invalid parameters raise `StreamlitAPIException` in the run that
declares them, shown like Streamlit's other API errors, with a stable
`error_id`:

| Condition | Message | `error_id` |
|---|---|---|
| `required` is neither a `bool` nor a `str` | ``` `required` must be True, False or a message string, not <type>.``` | `required-invalid-type` |
| `required=""` | ``` `required` cannot be an empty string. Pass True to use the default message.``` | `required-empty-message` |
| `validator` is neither callable nor `None` (widget or form) | ``` `validator` must be a callable or None, not <type>.``` | `validator-invalid-type` |
| `required` (other than `False`) or `validator` on a widget outside a form | ``` `required` and `validator` can only be used on widgets inside st.form.``` | `validation-outside-form` |

Errors found at submission time are raised with the rules, in the run of the
submission (FR-9):

| Condition | Message | `error_id` |
|---|---|---|
| A widget validator returns something other than `str` or `None` | ```The validator of "<label>" must return a message string or None, not <type>.``` | `validator-invalid-return` |
| The form validator returns something other than `str`, a mapping or `None` | ```The validator of form "<key>" must return a message string, a mapping of widget keys to messages, or None, not <type>.``` | `validator-invalid-return` |
| The form validator names a key that is not a widget of this form | ```The validator of form "<key>" returned an error for "<k>", which is not the key of a widget in this form.``` | `form-validator-unknown-key` |

On `st.pills` and `st.segmented_control`, `required` keeps Streamlit's
validation and errors: it is Streamlit's parameter.

These errors follow the extensions policy (A-9). They are
`StreamlitAPIException`s with kebab-case `error_id`s, and no message
suggests that the parameters exist on Streamlit.

### 4.7 Interactions with existing features

**FR-19. Widget identity.**

- `required`, `validator` and `skip_validation` do not take part in
  computing widget IDs.
- The same widget with and without them has the same ID. Changing them
  between runs never resets its value.

**FR-20. Callbacks and session state.**

- Validators follow the rules of callbacks: they can read
  `st.session_state`, and the elements they create are handled as a
  callback's are.
- They should not change state, since they can run on any submission.
- No new key appears in `st.session_state`.

**FR-21. Other form features.**

- `enter_to_submit`, `border`, `width` and `height` keep their Streamlit
  behavior.
- The rule that a form needs a submit button is unchanged.
- A disabled first submit button still disables Enter (§2.4).
- Widgets bound to query parameters (`bind=`) keep their Streamlit behavior.

**FR-22. Several forms.** Each form's rules and errors are independent. A
submission of one form neither checks nor clears the errors of another.

**FR-23. Testing.** In `blitnoi.testing.v1.AppTest`:

- widget wrappers expose `required` (the value given) and `validation_error`
  (the message shown after the last submission, or `None`);
- the error alerts of FR-13 and FR-14 appear in `at.error`, like `st.error`
  elements;
- submitting with `at.button(key=...).click().run()` applies the rules as a
  browser submission does;
- `required` and `validation_error` are attributes that Blitnoï adds to its
  own wrappers (extensions policy A-3). Streamlit 1.63's `AppTest` has
  neither name on any wrapper. On the `st.pills` and `st.segmented_control`
  wrappers, `required` reports Streamlit's parameter, so the name keeps a
  single meaning on each command (A-4).

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected** (extensions policy P-1, P-2). A
  valid Streamlit 1.63 script cannot pass `validator`, `skip_validation`, or
  `required` outside `st.pills` and `st.segmented_control`, where
  Streamlit's meaning is kept. It cannot set
  `blitnoi.forms.showRequiredMarker` either.
  - For such scripts, Blitnoï sends protobufs byte-identical to Streamlit's,
    in the same order and at the same points of the run, including
    `Form.clear_on_submit`. The same holds for every form that has no rule
    (FR-17), even when other forms of the script have rules.
  - Blitnoï serves the same `index.html`, and adds no log line, warning or
    file.
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before.
  - No part of this feature is ambient (P-3). Every behavior of §4 needs a
    parameter of §4.1 or the option of FR-15.
- **C-2. Signatures.**
  - The new parameters are keyword-only and come last, so positional calls
    keep working.
  - The signature parity check lists them as allowed Blitnoï extensions, on
    exactly the commands of §4.1 (extensions policy A-6).
  - Their docstrings mark them as "Blitnoï extension" (A-6).
- **C-3. Streamlit's `validate` and `required` stay as they are.**
  `st.text_input(validate=...)` keeps its client-side behavior and its part
  in the widget ID. `required` on `st.pills` and `st.segmented_control`
  keeps its meaning and its errors.
- **C-4. Documented difference for forms with rules.** In Streamlit, the
  defaults that `clear_on_submit` restores stay pending in the browser until
  the next submission (§2.4). In a form with rules, Blitnoï commits them once
  the submission's run ends (FR-17). Only scripts that use the new
  parameters can see this difference, and "Things that differ" in the README
  says so.
- **C-5. Portability back to Streamlit.**
  - A script that uses the new parameters raises `TypeError` on Streamlit.
  - The documentation gives the policy's single pattern (A-7): test
    `hasattr(st, "ext")`, and pass the parameters only then.
  - Streamlit reports a `[blitnoi.forms]` table in `config.toml` as "not a
    valid config option" and ignores it (K-5).
- **C-6. Convergence with Streamlit** (extensions policy A-5). Streamlit's
  maintainers want this feature (jrieke, 2023-09-07).
  - If Streamlit ships it with compatible semantics, Blitnoï adopts
    Streamlit's names and semantics. It keeps the Blitnoï names as aliases for
    at least one minor release, with a deprecation warning.
  - If Streamlit ships one of these names with different semantics,
    Streamlit's meaning wins at that baseline upgrade. The release notes then
    describe the change and Blitnoï's replacement.
  - **Status on 2026-09-14.** Streamlit is building validation widget by
    widget, and not on forms:
    - PR #15714 (merged 2026-08-03, in 1.63): the client-side regex
      `validate` of `st.text_input` (§2.4);
    - PR #15926 (merged 2026-07-15): an inline error, with `aria-invalid`
      and a `role="alert"` message, when `st.number_input` holds a value
      out of its range; it blocks the commit and the form's submission;
    - PR #16303 (open, last updated 2026-08-18): a server-side callable
      for `st.text_input`'s `validate`, from the same product spec
      (`specs/2025-12-03-text-input-validation`);
    - #13497 (open, milestone "Planned"): `required` on `st.text_input`,
      as a browser-level check like HTML's `required`. HTML's `required`
      accepts a value made only of whitespace, which FR-1 treats as
      empty.
  - PR #16303 is now the likeliest collision. As proposed:
    - `validate` also accepts `Callable[[str], bool | str]`: `True` is
      valid, `False` gives a generic message, and a `str` is the error
      message. Exceptions, other return types and a 10 s timeout fail
      closed with the generic message; the traceback is logged on the
      server only.
    - The callable runs when the user commits a value (blur or Enter)
      and when the form is submitted, through a new `widget_validation`
      backend operation (new fields in `BackMsg`, `ForwardMsg` and
      `TextInput`), without a rerun. The browser shows a spinner and an
      `aria-live` status, and holds the commit, or the form's submission,
      until the answer. A refused value never reaches the script, and a
      form still submits with a single rerun.
  - Against this specification:
    - It gives Streamlit's `validate` the second, server-side meaning
      that §9, Q1 ruled out: a regex or a callable, not both.
    - Its convention differs from `validator`'s (FR-2): `None` means
      valid for `validator`, but is an unexpected return type, so an
      error, for `validate`.
    - It refuses before the run, and the value stays uncommitted. This
      specification refuses in the submission's run, where the widgets
      return what the user entered (FR-11).
    - It covers one widget, and neither `required`, the form rule (FR-3)
      nor `skip_validation`.
  - Recommendation: do not start §7.5 before #16303 is decided. If it
    merges, Blitnoï ports it as parity at that baseline upgrade, and this
    specification is revised: the widget rule takes Streamlit's name and
    convention (`validate`, returning `True`, `False` or a `str`) on the
    other widgets of §4.1, and Blitnoï keeps only what Streamlit lacks:
    `required`, the form rule, `skip_validation` and clear on success.
- **C-7. Frontend tiers** (extensions policy §5).
  - The first delivery (§7.4, option A) uses Tier 0 only: the frontend
    bundle, `index.html` and the vendored `.proto` files are unchanged.
  - Any later frontend work (option B) is a Tier 3 patch set. When its
    Blitnoï fields are absent, every patched chunk renders exactly as the
    stock chunk, and `compat/run_e2e.py` runs against the patched bundle to
    verify this.

---

## 6. Documentation requirements

- **D-1.** The docstrings of the commands of §4.1 mark Blitnoï's `required`,
  `validator` and `skip_validation` as "Blitnoï extension" (extensions policy
  A-6), and document:
  - `required`: what counts as empty for that widget, and the default
    message;
  - `validator`: signature, return value, and that empty optional fields are
    not checked;
  - on `st.text_input`, how `validator` differs from `validate`.
- **D-2.** The docstrings of `st.form` and `st.form_submit_button` document
  the form `validator`, `skip_validation`, the refused-submission behavior
  (FR-11) and clear-on-success (FR-17). They mark the form `validator` and
  `skip_validation` as "Blitnoï extension" (A-6).
- **D-3.** The README's "Extensions" section (extensions policy D-1) lists
  the parameters and `blitnoi.forms.showRequiredMarker`, with their tier and
  status: Tier 0 for the first delivery, and Tier 3 for option B if it is
  delivered. It also explains C-4 and C-5, including the portability pattern
  (A-7) and how Streamlit treats a `[blitnoi.forms]` table (K-5).
- **D-4.** A short guide, "Validating forms". It covers:
  - a required-fields example and a cross-field example;
  - how to write good messages: say what to do, not only what is wrong;
  - why the server-side rules cannot be bypassed, unlike browser checks;
  - what the rules cannot do: live checks, focus (§7).

---

## 7. How it can be delivered (non-normative)

This section records the constraints that shape implementation. The
technical design belongs in a separate document.

Following the extensions policy (F-1), each piece uses the lowest frontend
tier that meets its need. The Tier column of §7.1 names that tier and says
why.

### 7.1 What the unchanged frontend and protocol allow

| Need | Feasible without changing the frontend? | Tier (policy §5) | How |
|---|---|---|---|
| Server-side checks at submission (N1 to N3, N5, N9) | **Yes** | Tier 0: the behavior lives entirely on the server | The submission's `BackMsg` carries every value of the form. In Blitnoï, `SessionState.on_script_will_rerun` applies the values and then calls `_call_callbacks`. The rules run between the two steps. They are stored in `WidgetMetadata` by the widget calls, as callbacks are. |
| Refusing the submission (N5) | **Yes** | Tier 0: server only | This is server-side only: the submit button's trigger value is reported as `False`, and its callback is skipped. |
| Error next to the field (N4) | **Yes** | Tier 0: the existing `Alert` proto | This uses existing protos: an `Alert` (`ERROR`) delta inserted right after the widget, in the same block. |
| Summary (N4) | **Yes** | Tier 0: the existing `Alert` proto | This uses existing protos: an `Alert` inserted before the first submit button. |
| Required marker | **Yes** | Tier 0: the existing label field, and the Markdown directives the frontend renders in it | This uses existing protos: `:red[*]` appended to the label that is sent. The ID is computed from the developer's label. |
| Keeping the input after a refused submission with `clear_on_submit=True` (N6) | **Yes, with a server-side clear** | Tier 0: the existing `Form.clear_on_submit` and `set_value` fields, sent differently only for forms with rules (P-2) | See §7.2. |
| `aria-invalid` and `aria-describedby` on any widget, focus on the first error | **No** | Tier 3 (§7.4, option B). No Tier 0 field reaches these attributes or focus. Tier 1 CSS can neither set attributes nor move focus. A Tier 2 component would replace Streamlit's widgets and change their rendering. | No proto field reaches these attributes, except the client-side rule of `st.text_input`. |
| Live checks, or disabling the submit button until the form is valid | **No** | None: no tier helps, since the server has no values | The server has no form values before submission. |
| Browser-side `required` | **No** | Tier 3, on `st.text_input` only (§7.4, option B) | Only `st.text_input` registers a submit validator, and it lets empty values through. |

The approaches the policy rejects (§5) are not options for any row: a
script that watches the DOM to set `aria-invalid` or move focus, overriding
browser globals, and forking or rebuilding the frontend.

### 7.2 The hard constraints

1. **The server does not see a form before it is submitted.** Pending
   values stay in the browser. Live validation and a submit button that is
   disabled until the form is valid are therefore out of reach, whatever the
   API. The Button proto has `disabled`, but the server cannot know when to
   set it. Setting it also disables Enter. For the same reason, an error
   cannot disappear while the user corrects the field (FR-12).

2. **`clear_on_submit=True` is carried out by the browser, and the server
   cannot undo it.** The browser clears synchronously, before the server
   answers. The defaults become *pending* form values.
   - Pushing the submitted values back with `set_value` would show them
     again, but would not remove the pending defaults.
   - At the next submission, every field the user did not touch would then
     send its default: **silent data loss**. This option is rejected.

   The only safe design is:
   - send `Form.clear_on_submit = false` for every form that has rules;
   - after a valid submission, reset its widgets on the server, the way
     `st.session_state[key] = default` already does. The widgets are sent
     again with `set_value`, which writes committed browser state and creates
     no pending change.

   Two consequences:
   - The form block is sent before its children, so Blitnoï only learns that
     a form has rules after sending the block. The technical design must
     choose between:
     - holding back the form block's delta until the form is complete;
     - sending the block again with the corrected flag, after checking that
       the frontend keeps the children of a block that is replaced by one of
       the same type;
     - using the rules the previous run declared, which is wrong on the
       first render.

     Whatever the choice, a form without rules must reach the browser
     exactly as in Streamlit: the same bytes, in the same order, at the same
     point of the run (P-2, C-1).
     - This excludes holding back every form block. A form whose children
       take time to compute would then appear later than in Streamlit.
     - The previous run's rules can serve only as a hint. A form that had
       rules in the previous run and has none now must still end up with
       the developer's `clear_on_submit`.
   - The reset must reach the browser at the end of the submission's run.
     Blitnoï sends the form's widget deltas again, with their defaults and
     `set_value`. It does not start a second run: that would run the
     script's side effects twice.

3. **Error alerts shift the elements that follow.** Inserting an alert moves
   every later element of the block one position down.
   - The browser keeps widget values by widget ID, pending ones included,
     so no value should be lost.
   - This must be checked for every widget of FR-1 and FR-2, text being
     typed included.
   - An alternative is a placeholder reserved after every widget that has a
     rule. It avoids the shift, but changes the delta stream of forms that
     use rules even when they are valid, and it must add no visible gap.

### 7.3 Accessibility limits

With existing protos, errors are announced (`role="alert"`) and placed next
to their fields, but not linked to them programmatically. A screen-reader
user hears the message when it appears, and again when reading the page in
order. However:

- the field itself is not announced as invalid;
- focus stays on the submit button.

That is acceptable for a first delivery. WCAG 3.3.1 *Error Identification*
asks that errors be identified and described in text, which this does. But
it is not the best possible experience, and it is the main reason to
consider option B below.

### 7.4 Options

- **A. Server-side only, with existing protos (recommended first).**
  - All of §4 except the programmatic links of FR-16.
  - No change to the frontend, the protocol or `scripts/fetch-streamlit-frontend.py`.
  - This is Tier 0 only (extensions policy §5).
- **B. A Tier 3 patch set on the pinned bundle, later** (extensions policy
  §5, Tier 3).
  - **Data.** Blitnoï-only fields would carry `required` and an error
    message for each widget.
    - They are declared in separate Blitnoï `.proto` files under
      `crates/blitnoi-proto/proto/blitnoi/`, each mirroring the widget message
      it extends.
    - Their field numbers are in the range 1000–1999, recorded in the
      registry file.
    - The vendored Streamlit `.proto` files stay unmodified, and no member
      is added to a `oneof`.
  - **Patches.** Small patches to the widget chunks would then:
    - set `aria-invalid` and `aria-describedby` on a widget in error. What
      `aria-describedby` points to is a choice for the technical design,
      for example a visually hidden copy of the message, like
      `st.text_input`'s;
    - move focus to the first field in error after a refused submission;
    - on `st.text_input` only, register a submit validator for `required`.
      It gives instant feedback with no round trip, through the chunk's
      existing error display.
  - **Limits of the tier.** Patches change attributes, text and small pieces
    of logic, never the layout or styles of existing elements.
    - Showing the error inside other widgets, as `st.text_input` does, would
      restyle them. Their errors stay the Tier 0 alerts of FR-13.
    - A browser-side `required` on other widgets would refuse the
      submission with nowhere to say why. They keep the server check only.
  - **Maintenance.**
    - `scripts/fetch-streamlit-frontend.py` applies the patches after it
      verifies the bundle's checksum.
    - The checksums of the patched chunks are recorded next to the bundle's.
    - A patch that no longer applies fails the fetch. Each patch is
      documented (this specification, the chunk, the change) and re-ported
      at each baseline upgrade.
      *2026-11-24:* 0.25.0 replaced the minified bundle and
      `scripts/fetch-streamlit-frontend.py` with the build from source
      (`scripts/build-session-frontend.py`), where the patch is a
      source diff of `frontend/patches/series` and one that no longer
      applies fails the build.
  - **Harmless when unused.** When the Blitnoï fields are absent, each
    patched chunk renders exactly as the stock one.
  - The server checks stay the reference (N9).
- **C. Upstream contribution.** Streamlit's maintainers want this feature. A
  contribution based on this specification, including the frontend part of
  B, is the best long-term outcome, and makes C-6 likely. Its timing is not
  under Blitnoï's control. Since they are building it widget by widget
  (C-6), a contribution would extend their model to `required` and to
  forms, rather than propose this specification's names.

### 7.5 Suggested delivery order

Wait for Streamlit's PR #16303 before step 1 (C-6): its outcome decides
the name and the convention of the widget rule.

1. `required`, widget `validator`, `skip_validation`, the refused-submission
   behavior, the error alerts, the summary and `AppTest`, for forms with
   `clear_on_submit=False`. This already fixes N1, N2, N4, N5, N7, N9 and N10.
2. Clear on success for `clear_on_submit=True` (§7.2, point 2): the need
   stated in the opening post.
3. The form `validator` (N3).
4. The required marker and its option.
5. Option B (Tier 3), if the accessibility review or users ask for it.

---

## 8. Acceptance criteria

- **AC-1. Parity.** `tests/test_streamlit_parity.py` and `compat/run_e2e.py`
  give the same results as before. A new parity scenario checks that forms
  without rules, with `clear_on_submit` `True` and `False`, send protobufs
  byte-identical to Streamlit's, in the same order (extensions policy P-2).
  - It covers forms that use none of the new parameters, and forms that pass
    only `required=False`, `validator=None` or `skip_validation=True`.
  - It covers a form without rules next to a form with rules in the same
    script.
  - The served `index.html` is unchanged.
- **AC-2. Required, refused.** In a form with
  `st.text_input("Name", required=True)` and a submit button with an
  `on_click` that increments a counter, submitting with an empty name:
  - makes the button return `False`, and leaves the counter unchanged;
  - shows `This field is required.` in an error alert right after the input;
  - shows the summary before the button.
- **AC-3. Required, accepted.** Filling the name and submitting again makes
  the button return `True` and runs `on_click` once. Both alerts are gone.
- **AC-4. Whitespace.** `"   "` counts as empty for `required=True` on
  `st.text_input` and `st.text_area`.
- **AC-5. Keep on failure, clear on success.** In a form with
  `clear_on_submit=True`, a required name and an optional comment:
  - submitting with only a comment keeps the comment in the page;
  - submitting again after filling the name returns both values in that run,
    then shows both fields empty;
  - a third submission, without editing, sends empty values. This proves
    that no stale pending value survives (§7.2).
- **AC-6. Validator.** `st.number_input("Age", value=None, validator=check_age)`:
  - with 12, the submission is refused with `You must be 18 or older.`;
  - with no value, the validator is not called and the submission is
    accepted;
  - with 30, it is accepted.
- **AC-7. Form validator.** A form validator that returns
  `{"end": "..."}` shows the message after the widget with key `end`. One
  that returns a string shows it in the summary. It is not called while a
  field has an error.
- **AC-8. Skip.** Submitting with a `skip_validation=True` button, while a
  required field is empty, returns `True` for that button and shows no
  error.
- **AC-9. Enter.** Pressing Enter in a text input submits through the first
  submit button, and its `skip_validation` setting decides whether the rules
  run.
- **AC-10. Errors persist across unrelated reruns.** After a refused
  submission, clicking an `st.button` outside the form keeps the errors on
  display.
- **AC-11. Identity.** Adding `required=True` to a keyed widget between two
  runs keeps its value. The widget ID is the same with and without it.
- **AC-12. Misuse.** Each row of FR-18 raises its message and `error_id`.
  `st.pills(..., required=True)` keeps Streamlit's behavior and errors. The
  `error_id`s are kebab-case, and no message suggests that the parameters
  exist on Streamlit (A-9).
- **AC-13. Coexistence with `validate`.**
  `st.text_input(type="email", required=True)`:
  - `abc` is refused in the browser with Streamlit's `Enter a valid email
    address.`, and no rerun happens;
  - an empty value reaches the server, and is refused with `This field is
    required.`.
- **AC-14. Exceptions.** A validator that raises shows the exception. The
  submit button returns `False`, and nothing is cleared.
- **AC-15. No injection.** A message that contains
  `<img src=x onerror=alert(1)>` or Markdown link syntax is displayed
  verbatim.
- **AC-16. Accessibility.** With NVDA and Firefox, a refused submission
  announces the summary and the field errors. An axe scan of the page after
  a refused submission reports no new violations.
- **AC-17. Marker.** A required text input's label shows `Name *`, with a red
  asterisk. It shows `Name` when the marker is turned off in any of these
  ways:
  - `showRequiredMarker = false` in a `[blitnoi.forms]` table;
  - `STREAMLIT_BLITNOI_FORMS_SHOW_REQUIRED_MARKER=false`;
  - `--blitnoi.forms.showRequiredMarker=false`.

  In every case, `AppTest` reports the label `Name` and `required == True`.
  `st.get_option("blitnoi.forms.showRequiredMarker")` returns the value set,
  and `st.set_option` on it raises `config-option-not-scriptable`.
- **AC-18. AppTest.** `validation_error` returns the shown message after a
  refused submission, and `None` after a valid one.
- **AC-19. Signatures.** The signature parity check passes with the new
  parameters in its allowlist, on exactly the commands of §4.1. Every
  docstring marks them as "Blitnoï extension" (A-6).
- **AC-20. Tier 3 (option B only).** These tests run against the pinned
  bundle (extensions policy D-3):
  - `scripts/fetch-streamlit-frontend.py` applies the patch set to the
    pinned bundle;
  - after a refused submission, the widgets in error have `aria-invalid`
    and `aria-describedby`, and focus is on the first of them;
  - `compat/run_e2e.py` against the patched bundle gives the same results as
    against the stock bundle.
    *2026-11-24:* 0.25.0 removed the minified bundle and
    `scripts/fetch-streamlit-frontend.py`: the frontend is built from
    source, and the browser tests compare it with Streamlit and with a
    reference recorded from the patched bundle.

---

## 9. Open questions

- **Q1. Parameter names.** Resolved by the extensions policy (§3, A-1 and
  A-4): `required`, `validator` and `skip_validation`, as keyword-only
  parameters on the commands of §4.1.
  - The A-4 check (2026-09-12) found no competing name. Streamlit's
    `develop` branch has no validation parameter on `st.form` or
    `st.form_submit_button`, and no open pull request adds one.
  - The only open proposal, #13497, asks for `required` on `st.text_input`
    (C-6).
  - Re-opened on 2026-09-14 for the widget rule: PR #16303 gives
    `validate` a server-side callable on `st.text_input` (C-6). The name
    and the convention are to be revised when it is decided.

  The reasons for these names were:
  - `required` is the issue's own proposal, and the HTML word.
  - For the rules, one could reuse Streamlit's `validate`, which would accept
    a callable as well as a regex. But on `st.text_input`, `validate` is a
    client-side rule that takes part in the widget ID and replaces the email
    and URL defaults. Giving it a second, server-side meaning would make it
    impossible to combine the two.
  - `skip_validation` is explicit where `formnovalidate` is obscure.
- **Q2. `st.pills` and `st.segmented_control`.** Resolved by the extensions
  policy (§3, A-4): `required` keeps Streamlit's meaning on these commands,
  and a mandatory choice there uses `validator`. Their `required` already
  means "cannot deselect". The recommendation is to keep it, and to document
  `validator=lambda v: "Choose an option." if v is None else None` for a
  mandatory choice.
  - **As built, this does not hold:** a widget's `validator` runs only on a
    value that is not empty (FR-8), and a selection that is not there counts
    as empty, so such a rule never runs. A mandatory choice there is the
    form's `validator` to demand, by the widget's key.
  - A different name on every widget, for example `mandatory`, would avoid
    the exception.
  - But it would go against the request and Streamlit's likely choice.
- **Q3. How errors look.** The recommendation is the `st.error` alert, for its
  `role="alert"`.
  - A lighter red caption under the field, which is closer to usual form
    design, would not be announced by screen readers.
  - The in-field style of `st.text_input` is not available on other
    widgets, even with option B: Tier 3 patches do not restyle existing
    elements (§7.4).
- **Q4. Values after a refused submission.** The recommendation is that
  widgets return what the user entered (FR-11), because that is what the
  page shows.
  - The alternative is to return the last valid values. It keeps invalid data
    away from code outside `if submitted:`, but then the script and the
    page disagree.
- **Q5. Outside forms.** jrieke mentions "maybe also for certain widgets in
  general". Outside a form, a rule could:
  - skip the widget's `on_change`;
  - show the error after each change.

  The recommendation is to raise `validation-outside-form` for now, which
  keeps the option open without committing to semantics.
- **Q6. Namespacing.** Resolved by the extensions policy (§3, A-1; §6,
  D-2): extension parameters on existing commands are allowed as
  keyword-only parameters, and the README's "optional and namespaced"
  wording becomes a pointer to A-1 and A-2. The README says that Blitnoï extensions will be
  "optional and namespaced". Keyword parameters on existing commands are
  optional but not namespaced. As in the alt-text specification, the
  proposal is to allow extension parameters that satisfy C-1, and to update
  the README wording.
- **Q7. Imperative clearing (#3684).** Should `form.clear()` and
  `form.prevent_clear()` follow? They serve developers whose checks cannot
  be expressed as rules, such as a failed database write. They are feasible
  with the server-side clear of §7.2. The recommendation is a separate
  specification after step 2 of §7.5.
- **Q8. Required marker default.** The recommendation is on by default, since
  it is only visible in forms that use `required`, with the option to turn
  it off. The alternative is off by default, which leaves labels exactly as
  written.
- **Q9. Frontend layer.** Resolved: option B was delivered on 2026-09-18
  (§10), as a Tier 3 patch set, whose maintenance the extensions policy
  (§5) accepts. It is the only way to get instant required checks,
  `aria-invalid` and focus management.

---

## 10. Delivery notes

What the deliveries of 2026-09-16 and 2026-09-18 settled where this
specification left room, and where they depart from §7.

- **Clearing is the browser's, when the server says** (§7.2, FR-17). §7.2
  has the server reset the widgets with `set_value`. Two things rule that
  out:
  - `st.file_uploader`, `st.camera_input` and `st.audio_input` have no
    `set_value`: the server cannot empty them;
  - a widget writes its reset value in a React effect, after the render, so
    the browser cannot commit the defaults in the same step as it resets
    them.

  The form's block goes with `clear_on_submit` off, and at the end of the
  run of an accepted submission it goes again with Blitnoï's
  `blitnoi_form_clear` (field 1004 of `Block`), a number that changes with
  each clear. The patched form component emits the form's `formCleared` when
  the number changes, which is what the browser does at submission: every
  widget resets as Streamlit resets it, uploads included, and the defaults
  are pending values of the form. So C-4 does not arise: as on Streamlit, a
  rerun that is not a submission still returns the submitted values, and the
  defaults go with the next submission (AC-5 holds). A form that had rules
  in its last run goes without the flag at once; any other goes with the
  developer's flag, and again without it when its first rule is declared,
  since a block the browser receives twice keeps its children. At the end of
  the run, a form that had rules and has none now gets the flag back. A run
  that `st.rerun()` cuts short before the form is shown keeps the clear for
  the next one; a run a newer one stops does too.
- **The required marker** (FR-15) is `:red[\*]`, escaped so that an asterisk
  in the label does not make it emphasis. `AppTest` reports the label
  without it, and `required` as the value given: `True` for `True`.
- **Messages are plain text** (FR-13, AC-15). The first delivery gave the
  message to `st.error`, as Markdown, and an emoji that started it became
  the alert's icon. A message is now escaped, so that it shows as written;
  `AppTest` reports it unescaped. A bare web address still becomes a link,
  as in any alert.
- **Option B** (§7.4), on the patched bundle, as Q9 left open:
  - each widget of FR-1 and FR-2 takes `blitnoi_validation_error` (field
    1005), the message it shows since the last submission, and those of
    FR-1 `blitnoi_required` (1006), the message of `required`; the error
    alert takes `blitnoi_describes` (1008 of `Alert`), the ID of the widget,
    and gets the ID `blitnoi-error-<widget ID>`, which the widget's
    `aria-describedby` names; the form's block takes `blitnoi_form_focus`
    (1007), sent at the end of the run of a refused submission, on which
    focus moves to the first element marked `aria-invalid`, or the first
    control in it one can tab to;
  - text fields, number, date and time fields, selects, radio groups,
    checkboxes, toggles and sliders carry the states themselves, through
    their React Aria props or their input's attributes. `st.file_uploader`,
    `st.camera_input`, `st.audio_input`, `st.color_picker`, `st.pills` and
    `st.segmented_control` have no field that could: their container becomes
    a group named by the label, which carries them. `st.feedback`'s rating
    group carries them;
  - a required field is named by its label without the asterisk, since
    several widgets give their raw label, Markdown included, as
    `aria-label`: with the Tier 0 marker alone, a screen reader would have
    read the directive. The visible label keeps it;
  - a required `st.text_input` left blank, or only spaces, is refused by the
    browser at submission, with its message in the field, as `validate`
    refuses a value. AC-13 then reads: an empty value is refused in the
    browser with `This field is required.`, and no run happens;
  - `tests/test_form_validation_browser.py` checks the states, the links to
    the alerts and the focus against the patched bundle (AC-20), and a form
    without rules gives the same DOM on the stock and the patched bundles.
    AC-16's pass with NVDA and an axe scan are not automated, and were not
    run.
- **Fixes to the first delivery.** `st.datetime_input` did not take
  `required` and `validator` (FR-1, FR-2); a single-select `st.pills` or
  `st.segmented_control` refused a submission without showing its message.
- **AC-1** is `test_forms_without_rules_match_streamlit_next_to_one_with_rules`
  in `tests/test_streamlit_parity.py`: forms without rules, with
  `clear_on_submit` on and off, some passing only `required=False`,
  `validator=None` and `skip_validation=True`, next to a form with rules,
  give Streamlit's protobufs.

## 11. Convergence with Streamlit 1.65 and 1.67

Streamlit 1.65 gives st.text_input (#16956) and st.number_input (#17023)
a `required` of its own: a bool, checked in the browser, which refuses to
commit a blank value, inside a form or out of it. Same name, other
semantics: under policies A-5 and P-1, Streamlit's wins on these two
widgets on 2026-10-03.

| | Streamlit 1.65 | Blitnoï before |
|---|---|---|
| Value | `bool` | `bool`, or a message |
| Outside a form | allowed: an empty commit is refused | raised `validation-outside-form` |
| Checked | in the browser, no rerun | on the server, in a run where the submit button returns `False` |
| Error | in the field, fixed text | an alert after the widget, and the form's summary |
| Label | `(required)`, from the frontend | red asterisk, `blitnoi.forms.showRequiredMarker` |
| Widget ID | hashed when unkeyed | never |

- On these two widgets, `required` takes Streamlit's place in the
  signature, after `disabled`, and is sent in Streamlit's field; Blitnoï's
  field 1006 and the asterisk go. A string, Blitnoï's message form, raises
  `required-message-not-supported`, which points to `validator` for a
  message of one's own (decided on 2026-09-26, A-4).
- `validator` stays, with the rest of this specification: `skip_validation`,
  clear on success, the summary and focus.
- `skip_validation` covers the browser's checks too. Streamlit's `required`
  is a submit validator of the form, which `submitForm` runs before it sends
  anything, so a blank required field held back a "Cancel" button: no run,
  and a `dismissible=False` dialog that could not be closed (found in a
  production app on 0.15.0). Blitnoï's field 1012 on `Button`,
  `blitnoi_skip_validation`, marks such a button, and the patched
  `submitForm` runs no validator for a submission made with it: the button
  clicked, or for Enter in a field, the form's first one, which the server
  also sees as pressed (7165-form-rules-skip-validation.toml; patch 0003 on
  the session frontend). Fixed on 2026-10-06.
- Every other widget keeps Blitnoï's `required` until its upstream one lands:
  Streamlit's next waves name text_area, date_input, time_input,
  datetime_input and selectbox, then multiselect, radio, pills,
  segmented_control and the three uploaders. Each converges the same way.
- **Streamlit 1.67** brings that first wave: st.text_area (#17590),
  st.date_input (#17165), st.time_input (#17420), st.datetime_input
  (#17565) and st.selectbox (#17676) take Streamlit's `required`, a bool
  after `disabled`, checked in the browser, which enters the ID of an
  unkeyed widget only. Blitnoï's converges as on the two inputs of 1.65,
  on 2026-11-06: field 1006 retires on the five messages, a message string
  raises `required-message-not-supported`, the asterisk goes, and the
  bundle's and the session frontend's patches keep only `validator`'s
  error state (`7165-form-rules-*.toml`, patch 0004). Blitnoï's `required`
  remains on st.checkbox and st.toggle, st.radio, st.multiselect, the
  uploaders, st.audio_input, st.camera_input and st.feedback.
- What apps see: an unkeyed widget with `required` changes ID once; a blank
  required field no longer produces a run; `AppTest` no longer refuses such
  a submission, Streamlit's `required` not being enforced by AppTest.

---

## Appendix A. Evidence

- Issue #7165:
  - opening post (bararan, 2023-08-12, 144 👍), with a link to the forum
    thread "Make input fields required using st.form";
  - comments by CHerSun (2023-08-25, 2023-08-27 with a gist, 2024-04-20),
    lucasrodes (2023-08-27), jrieke (2023-09-07, 38 reactions),
    CJNA (2024-04-20) and sfc-gh-jcarroll (2024-05-10, the fragment
    example);
  - the triage bot (2023-08-12).
- Issue #4367 (thunderbug1, 2022-02-04): the `form.prevent_clear()`
  proposal; mknd7's comment (2022-05-14); closed as a duplicate of #3684
  (carolinefrasca, 2022-11-10).
- Issue #7822 (edsaac, 2023-12-08): a disabled submit button bypassed by
  Enter, fixed.
- A GitHub search of form issues, by reactions: #7165 (144), #3790 (95,
  closed, `<form>` element and Enter to submit), #3684 (25, open), #4892
  (17), #8042 (9), #7822 (9), #5498 (6, open).
- Streamlit pull requests and issues, checked 2026-09-14:
  - PR #15714, "Add client-side validation to st.text_input": merged
    2026-08-03;
  - PR #15926, "Custom validation UI for number input": merged
    2026-07-15;
  - PR #16303, "Add server-side validation to st.text_input": open, last
    updated 2026-08-18. It adds `runtime/widget_validator_manager.py` and
    `runtime/widget_validation_handler.py`, and changes `BackMsg.proto`,
    `ForwardMsg.proto`, `TextInput.proto`, `WidgetStateManager.ts` and
    `BackendOperationClient.ts`;
  - issue #13497, "Add required* parameter in st.text_input": open,
    milestone "Planned", last updated 2026-08-22.
- Streamlit 1.63.0 sources:
  - `elements/form.py`: the form and `form_submit_button` docstrings,
    `clear_on_submit` set only as a proto flag;
  - `elements/widgets/text_widgets.py`: `validate`, the email and URL
    defaults, `key_as_main_identity={"max_chars", "validate"}`;
  - `elements/widgets/button_group.py`: `required` on pills and segmented
    control.
- Streamlit 1.63.0 frontend bundle, `frontend/build/static/js/`:
  - `index.*.js`, `WidgetStateManager`: `submitForm` (runs the submit
    validators, copies pending values, sends, then emits `formCleared`),
    `createWidgetState` (pending only when `fromUser`),
    `allowFormEnterToSubmit` (checks the first submit button's `disabled`);
  - `TextInput.*.js`: `addFormSubmitValidator`; empty values pass; the red
    border, the error icon with tooltip, `aria-invalid`, `aria-describedby`,
    and the visually hidden `role="alert"` span;
  - `useBasicWidgetState.*.js`: form clear writes defaults with
    `fromUser: true`; `setValue` from the server writes with
    `fromUser: false`;
  - `ErrorElement.*.js`: `role="alert"` on error and warning alerts;
  - `FormSubmitContent.*.js`: the submit button is disabled while uploads
    are in progress.
- Vendored protobufs, `crates/blitnoi-proto/proto/streamlit/proto/`:
  - `Block.proto` `Form`: `form_id`, `clear_on_submit`, `border`,
    `enter_to_submit`;
  - `Button.proto`: `disabled`, `is_form_submitter`;
  - `TextInput.proto`: `validate_regex`, `validate_message`;
  - `ButtonGroup.proto`: `required`;
  - `Alert.proto`;
  - no other validation or error field on any widget.
- Blitnoï:
  - `python/blitnoi/_form.py`;
  - `python/blitnoi/_widgets.py` (`text_input` with `validate`);
  - `python/blitnoi/_state.py` (`on_script_will_rerun`, `_call_callbacks`,
    `WidgetMetadata`).
- WCAG 2.2 success criteria 3.3.1 *Error Identification*, 3.3.2 *Labels or
  Instructions* and 4.1.3 *Status Messages*.

## Appendix B. Glossary

- **Pending value:** a value that the browser holds for a form widget and
  has not yet sent to the server. It is sent at submission.
- **Committed value:** a value that the browser has sent, or will send, to
  the server with the next rerun request.
- **Rule:** `required`, a widget `validator` or a form `validator`.
- **Refused submission:** a submission in which at least one rule failed.
  The run takes place, but the submit button returns `False`.
- **Server-side clear:** resetting a form's widgets to their defaults from
  the server, by sending them again with `set_value`, instead of letting the
  browser clear the form at submission.
