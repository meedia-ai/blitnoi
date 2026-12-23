# Functional specification: focus on a widget

| | |
|---|---|
| Source request | [streamlit/streamlit#3899](https://github.com/streamlit/streamlit/issues/3899), "Set focus on a widget, e.g. for `st.text_input`" |
| Related requests | [7165](speci_issue_7165.md) (form validation, whose patch moves focus to the first field in error), [#7069](https://github.com/streamlit/streamlit/issues/7069) (autocomplete in `st.chat_input`, which already takes focus on its own) |
| Status | Delivered ([Extensions](../extensions/focus.md)), part of the round of small gains of 2026-09-26 |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `1408996` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | 7165's patch set: Blitnoï fields decoded by the patched bundle, and the focus routine of `7165-form-rules-form.toml` |

---

## 1. Summary

A page that opens on a search box, a login form or a chat should put the
cursor there; on Streamlit, the viewer clicks first. #3899 asks for a way to
give a widget focus. Blitnoï adds **`focus`**, a keyword-only parameter of
the input widgets: `st.text_input("Search", focus=True)` puts the keyboard
focus in the field when the widget appears on the page. Tier 3: one Blitnoï
field, read by one patch of the element renderer, which reuses 7165's
focus routine.

## 2. Understanding the need

- **#3899**, opened 2021-10-12, 51 👍, `type:enhancement`. The request:
  "set focus on a widget, e.g. for `st.text_input`, so that the user can
  start typing right away"; later comments want the same after a button
  click, and for `st.number_input` and `st.selectbox`. The workaround is a
  `components.html` script that searches the DOM for the input, which
  breaks with the markup. No design from the maintainers; `st.chat_input`
  alone focuses itself.
- 7165's form patch already finds the first focusable control inside an
  element and calls `.focus()` on it, when the server sends a new number in
  `blitnoiFormFocus`.
- Every element reaches the page through one renderer, the element
  container (`stElementContainer` in `index.*.js`), which sees the element's
  message.

## 3. Goals and non-goals

- **G1.** A widget appears with the keyboard focus when its command says
  so, on every input widget where a control can take focus.
- **G2.** Focus is taken when the widget *appears*, not at every rerun:
  typing in another field, which reruns the script, must not send the
  cursor back.
- **G3.** Nothing changes for a widget without the parameter, and nothing
  changes on an unpatched bundle but the absence of focus.
- **Non-goals.** Moving focus to a widget already on the page from a
  later run (`bn.ext.focus(key)`): a later specification, with the nonce
  mechanism 7165 uses. Focus on non-input elements. Scrolling the widget
  into view beyond what the browser does on focus.

## 4. Functional requirements

- **FR-1.** `focus: bool = False`, keyword-only, after Streamlit's
  parameters and Blitnoï's `required` and `validator` (A-1), on
  `st.text_input`, `st.text_area`, `st.number_input`, `st.selectbox`,
  `st.multiselect`, `st.date_input`, `st.time_input`, `st.datetime_input`,
  `st.slider`, `st.select_slider`, `st.checkbox`, `st.toggle`, `st.radio`,
  `st.color_picker`, `st.file_uploader`, `st.audio_input`,
  `st.camera_input`, `st.pills`, `st.segmented_control`, `st.feedback`,
  `st.button`, `st.download_button`, `st.form_submit_button` and
  `st.chat_input`.
- **FR-2.** With `focus=True`, the element carries the Blitnoï field
  `blitnoi_focus` (bool, number 1010 in FIELDS.md) on the `Element` message.
  With `False`, nothing is sent, and the message is Streamlit's byte for
  byte.
- **FR-3.** The patched element renderer, when it mounts an element whose
  message has the field, immediately tries to move focus to the
  element's first control that can take focus: the routine of 7165
  (`input, textarea, select, button, [tabindex]`, visible, `tabIndex >= 0`).
  A widget rendered as a group of controls (radio, pills, checkbox) gets
  focus on its first control.
  If its control is still loading, retry on animation frames, at most 180
  times, cancelling the pending retry on unmount (latency review, point 12).
- **FR-4.** It does that once per mount. A rerun that keeps the element
  (same ID) does not move focus; a rerun that recreates it (new key, a
  new page, a dialog opened) does.
- **FR-5.** When two elements ask on the same run, the last one mounted
  wins, as the browser applies the calls in order; the documentation says
  to ask on one.
- **FR-6.** Under `AppTest`, the wrappers of these widgets expose
  `.focus`, `True` when the command asked for it.
- **FR-7.** A non-bool `focus` raises `StreamlitAPIException` with
  `error_id="focus-not-bool"` (A-9).
- **FR-8.** In a form, `focus=True` on a field puts the cursor there when
  the form appears; a refused submission (7165) then moves it to the first
  field in error, as today: 7165's move happens later and wins.

## 5. Compatibility requirements

- **C-1.** The signature allowlist (A-6) gains `focus` for each command;
  the docstrings get their "Blitnoï extensions" entry.
- **C-2.** Without `focus`, the message and the page are unchanged; the
  parity scenarios pass.
- **C-3.** On Streamlit, `focus=` raises `TypeError` (A-7).
- **C-4.** The decoding patch reads field 1010 on `Element`; an old bundle
  ignores it as unknown bytes.

## 6. Documentation requirements

- **D-1.** A section "Focus" in `docs/extensions.md`, in the table and
  with two examples: a search page, and a dialog whose first field takes
  focus.
- **D-2.** The README's extension table gains a row.
- **D-3.** FIELDS.md gains the row for 1010.

## 7. Delivery (non-normative)

- `crates/blitnoi-proto/proto/blitnoi/Element.proto`: `optional bool
  blitnoi_focus = 1010`; FIELDS.md.
- `crates/blitnoi-py`: a `set_focus(delta)` function like `set_form_rules`,
  which sets the field on the element.
- `_widgets.py` and the other command modules: the parameter, the check,
  the call; the allowlist in `tests/test_api_signatures.py`; `_docs.py`.
- `frontend/patches/3899-focus-decode.toml`: the `case 1010` in
  `Element`'s decoder, in `protobuf.*.js`, as 7165's decode patch adds its
  cases. `frontend/patches/3899-focus-element.toml`: a `useEffect` with no
  dependencies in the element container of `index.*.js`, which finds the
  container's node and focuses its first focusable control when
  `node.element.blitnoiFocus` is set. Record with
  `scripts/fetch-streamlit-frontend.py --record`.
  *2026-11-24:* Blitnoï removed the minified bundle with its `.toml`
  patches and `scripts/fetch-streamlit-frontend.py`; the source patches of
  `frontend/patches/series` carry this change.
- `tests/test_focus.py`: the field, the wrappers, the exception, the
  allowlist; `tests/test_focus_browser.py`: `document.activeElement` after
  load, after a rerun caused by another widget, and after a dialog opens.

## 8. Acceptance criteria

1. `st.text_input("q", focus=True)`: after the page loads,
   `document.activeElement` is the field's `<input>`.
2. Typing in a second field and pressing Enter reruns the script; the
   active element stays the second field.
3. `st.selectbox(..., focus=True)` and `st.radio(..., focus=True)`: the
   active element is their first focusable control.
4. `@st.dialog` with `st.text_input(..., focus=True)`: opening the dialog
   puts focus in the field.
5. Without `focus`, the element's bytes are identical to today's.
6. `focus="yes"` raises `focus-not-bool`; `AppTest`'s `text_input[0].focus`
   is `True` when asked.
