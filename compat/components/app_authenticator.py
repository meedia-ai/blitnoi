# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""streamlit-authenticator, as its documentation shows it (compat/run_components.py)."""

import streamlit as st
import streamlit_authenticator as stauth

st.text("first")
creds = {
    "usernames": {
        "jsmith": {
            "email": "j@x.org",
            "first_name": "J",
            "last_name": "S",
            "password": "abc",
        }
    }
}
a = stauth.Authenticate(creds, "cookie", "k" * 32, 1)
a.login()
st.text("done")
