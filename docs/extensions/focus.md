# Focus

A page that opens on a search box, a sign-in form or a chat should put the
cursor there. `focus=True` on an input widget, a button or `st.chat_input`
does that ([specification](../specs/speci_issue_3899.md)):

```python
query = st.text_input("Search", focus=True)
```

- The widget takes the keyboard focus **once, when it appears** on the
  page: a rerun that keeps it, such as typing in another field, leaves the
  focus where the viewer put it. A widget that appears again, in a dialog
  that opens or on a page the viewer navigates to, takes it again.
- Focus goes to the widget's first control: the field of a text or number
  input, the first option of a radio or a group of pills, the button.
- Ask on one widget of a page. When several ask in the same run, the last
  one shown wins.
- In a form, a field with `focus=True` takes the cursor when the form
  appears; a refused submission then moves it to the first field in error
  ([form validation](form-validation.md)).
- `focus` takes `True` or `False`; anything else raises `focus-not-bool`.

A dialog whose first field takes the focus as it opens:

```python
@st.dialog("New item")
def new_item():
    name = st.text_input("Name", focus=True)
    if st.button("Add"):
        st.session_state.items.append(name)
        st.rerun()
```

In `AppTest`, a widget's `.focus` says whether it asked. The field reaches
the page through Blitnoï's frontend; on Streamlit, nothing takes focus.
