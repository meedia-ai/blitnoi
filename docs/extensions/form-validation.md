# Form validation

A form can refuse a submission: `required` on the widgets that can be
empty, `validator` on any input widget and on `st.form` itself, and
`skip_validation` on the buttons that submit without checking, such as
"Cancel".

```python
def check_dates():
    if st.session_state.end < st.session_state.start:
        return {"end": "The end date must be after the start date."}
    return None


with st.form("signup", validator=check_dates):
    name = st.text_input("Name", required=True)
    email = st.text_input("Email", type="email", required=True)
    bio = st.text_area(
        "About you",
        validator=lambda v: (
            "Tell us a little more about yourself." if len(v) < 20 else None
        ),
    )
    terms = st.checkbox("I accept the terms", required="You must accept the terms.")
    age = st.number_input(
        "Age",
        value=None,
        step=1,
        validator=lambda v: "You must be 18 or older." if v < 18 else None,
    )
    start = st.date_input("Start", key="start")
    end = st.date_input("End", key="end")
    submitted = st.form_submit_button("Sign up")
    st.form_submit_button("Cancel", skip_validation=True)

if submitted:  # True for a valid submission only
    save(name, email, bio, terms, age, start, end)
```

**`required` on `st.text_input`, `st.number_input`, `st.text_area`,
`st.selectbox`, `st.date_input`, `st.time_input` and `st.datetime_input` is
Streamlit's**: a bool, checked in the browser, which refuses to
commit a blank value, in a form or out of it, and shows Streamlit's own error
in the field. What follows is Blitnoï's `required`, on the other widgets
(st.checkbox, st.toggle, st.radio, st.multiselect, the uploaders,
st.audio_input, st.camera_input and st.feedback), until Streamlit brings theirs
([what changed](../specs/speci_issue_7165.md#11-convergence-with-streamlit)).
On these seven widgets, `required` takes no message of your own, and a
`validator` does not run for a blank value: to refuse one in your own words,
use the form's `validator`. A submit button with `skip_validation=True` submits
past it all the same, like HTML's `formnovalidate`: Blitnoï's frontend skips
the browser's checks for that button, and for Enter in a field when it is the
form's first one.

- The rules run on the server, in the run the submission triggers, after the
  submitted values reach `st.session_state` and before any callback.
- A refused submission shows an error alert after each widget in error, and
  a summary before the form's first submit button. Every submit button
  returns `False`, no `on_click` runs, and the script sees what the user
  entered, which is what the page shows.
- `required=True` says `This field is required.`; a string says it in your
  own words. A widget's `validator` is called with the widget's value and
  returns a message, or `None` when the value is good. It is not called for
  an empty optional field.
- A form's `validator` takes no argument, reads `st.session_state`, and
  returns a message for the form, a mapping of widget keys to messages, or
  `None`. It runs only once no widget is in error.
- The errors stay until the form's next submission. Editing a field does not
  remove its message: the server does not see the edit before the next
  submission.
- A widget's `validator` is not called for a value that is not there, which
  is what `required` is for. On `st.pills` and `st.segmented_control`,
  where `required` keeps Streamlit's meaning, "cannot deselect", a mandatory
  choice is the form's validator's to demand:
  `return {"kind": "Choose an option."} if st.session_state.kind is None else None`.
- The parameters take no part in a widget's identity: adding one never
  resets a value. The exception is Streamlit's `required`, on the seven
  widgets above: it is part of the ID of a widget without a key.
- A message is shown as it is written, never as Markdown or HTML, so it may
  repeat what the person typed.
- A summary whose first submit button sits in columns or a container of the
  form, as `ok, cancel = st.columns(2)` puts it, goes before that block, so
  that it spans the form rather than a column.
- With `blitnoi.i18n.translateBuiltins`, the summary and "This field is
  required." follow the session's language, as Streamlit's own texts do
  (see Internationalization).

**`clear_on_submit=True` clears on success only.** A form with rules is
cleared once its submission is accepted, never when it is refused, whose
fields keep what was typed. The run of the accepted submission still sees
the submitted values; the page shows the defaults once it ends, as a
browser clears a form without rules at submission, and they go with the
form's next submission. A button with `skip_validation=True` submits and
clears too. The form's block reaches the browser with `clear_on_submit`
off, and the server has the frontend clear it once it has accepted
the submission, so that every widget clears as Streamlit clears it, uploads
included.

**A required widget is marked.** With Blitnoï's `required`, its visible label
ends with a red asterisk, `I accept the terms *`, which the label AppTest
reports and the widget's ID leave out; the seven widgets whose `required` is
Streamlit's show Streamlit's "(required)" instead. The
`blitnoi.forms.showRequiredMarker` option, on by default, turns the asterisk
off for the whole app, for labels that say "(required)" themselves:

```toml
[blitnoi.forms]
showRequiredMarker = false
```

It is also set by `STREAMLIT_BLITNOI_FORMS_SHOW_REQUIRED_MARKER` and
`--blitnoi.forms.showRequiredMarker`, and read by `st.get_option`; a script
cannot set it. Streamlit warns that a `[blitnoi.forms]` table is not a valid
config option, and ignores it.

**Screen readers and the keyboard.** Every message is an alert, which
screen readers announce. On Blitnoï's frontend:

- a field in error is marked invalid, and points to its message
  (`aria-invalid` and `aria-describedby`), until the next submission;
- a required field is marked required (`aria-required`), and named by its
  label without the asterisk;
- after a refused submission, focus moves to the first field in error.

Widgets that have no field of their own to carry these states, such as
`st.file_uploader`, `st.camera_input`, `st.color_picker` and `st.pills`,
become a group named by their label, which carries them. A form without
rules renders exactly as on Streamlit.

A script that must also run on Streamlit, where these parameters raise
`TypeError`, passes them only on Blitnoï:

```python
rules = hasattr(st, "ext")
terms = st.checkbox("I accept the terms", **({"required": True} if rules else {}))
```
