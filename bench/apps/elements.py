# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Every element the other apps leave out, once each: text, status, media,
the other chart libraries, maps, layout containers, a fragment and a dialog.
A slider sets how many points the charts and the map draw. st.pdf is left
out: Blitnoï does not show PDFs."""

import base64
import io
import wave

import altair as alt
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pydeck as pdk
import streamlit as st

# One second of a 16×16 blue square, in WebM: the smallest video that plays.
VIDEO = base64.b64decode(
    "GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAJFEU2bdLpN"
    "u4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHWTbuMU6uEElTDZ1OsggEjTbuMU6uEHFO7a1Os"
    "ggIv7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmsCrX"
    "sYMPQkBNgIxMYXZmNjIuMy4xMDBXQYxMYXZmNjIuMy4xMDBEiYhAj0AAAAAAABZUrmvIrgEA"
    "AAAAAAA/14EBc8WIUuVck8bSoW6cgQAitZyDdW5kiIEAhoVWX1ZQOIOBASPjg4QO5rKA4JCw"
    "gRC6gRCagQJVsIRVuYEBElTDZ/tzc59jwIBnyJlFo4dFTkNPREVSRIeMTGF2ZjYyLjMuMTAw"
    "c3PWY8CLY8WIUuVck8bSoW5nyKFFo4dFTkNPREVSRIeUTGF2YzYyLjExLjEwMCBsaWJ2cHhn"
    "yKFFo4hEVVJBVElPTkSHkzAwOjAwOjAxLjAwMDAwMDAwMAAfQ7Z1QIbngQCjvIEAAIDwAgCd"
    "ASoQABAAAEcIhYWIhYSIAgICdaoD+AP6Ag1NGAD+9IiH/2Gakx+ef9hn//l/rc4LX/LjgKOV"
    "gQD6ALEBAAEQEAAYABhYL/QACAAAo5WBAfQAsQEAARAQABgAGFgv9AAIAACjlYEC7gCxAQAB"
    "EBAAGAAYWC/0AAgAABxTu2uRu4+zgQC3iveBAfGCAaPwgQM="
)


@st.cache_resource
def media() -> dict:
    """The image and the sound, made once for every session."""
    y, x = np.mgrid[0:120, 0:160]
    image = np.stack([x * 255 // 160, y * 255 // 120, np.full_like(x, 180)], -1)
    rate = 8000
    tone = (np.sin(2 * np.pi * 440 * np.arange(rate // 2) / rate) * 12000).astype(
        np.int16
    )
    sound = io.BytesIO()
    with wave.open(sound, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(tone.tobytes())
    return {"image": image.astype(np.uint8), "audio": sound.getvalue()}


@st.dialog("Details")
def details() -> None:
    st.write("Only opened by the button: a dialog shows on top of the page.")


@st.fragment
def counter() -> None:
    if st.button("Count", key="count"):
        st.session_state.count = st.session_state.get("count", 0) + 1
    st.text(f"Counted {st.session_state.get('count', 0)} times.")


assets = media()
st.logo(assets["image"])
st.title("Elements")
points = st.slider("Points", 50, 1000, 300, step=50)
st.query_params["points"] = str(points)

rng = np.random.default_rng(2)
walk = pd.DataFrame(
    {"step": np.arange(points), "value": rng.normal(0, 1, points).cumsum()}
)

# Text.
st.text("Plain text, as it is typed.")
st.latex(r"\int_0^1 x^2 \, dx = \frac{1}{3}")
st.badge("New", icon=":material/star:", color="green")
st.divider()
with st.echo():
    total = int(walk["value"].abs().sum())
st.write_stream(iter(f"The walk wanders {total:,} units in all.".split(" ")))
st.help(media)
st.html("<p><b>HTML</b>, inline.</p>")
st.space("small")
st.page_link("https://docs.streamlit.io", label="Documentation", icon="📖")

# Status.
st.error("An error message.")
st.warning("A warning message.")
st.exception(ValueError("An exception, as a script reports one."))
st.progress(points / 1000, text="Points drawn")
with st.spinner("Working..."):
    pass
with st.status("Done", state="complete"):
    st.write("Every step finished.")
st.balloons()
st.snow()

# Media.
image_column, sound_column = st.columns(2)
image_column.image(assets["image"], caption="A gradient")
sound_column.audio(assets["audio"], format="audio/wav")
sound_column.video(VIDEO, format="video/webm")

# Charts from the other libraries.
st.vega_lite_chart(
    walk,
    {"mark": "line", "encoding": {"x": {"field": "step"}, "y": {"field": "value"}}},
)
figure, axes = plt.subplots(figsize=(6, 2))
axes.plot(walk["step"], walk["value"])
st.pyplot(figure)
plt.close(figure)
st.graphviz_chart("digraph { browser -> server -> script; script -> browser }")
st.mermaid_chart("graph LR; browser --> server --> script --> browser")
st.echarts_chart(
    {
        "xAxis": {"type": "category", "data": walk["step"].tolist()},
        "yAxis": {"type": "value"},
        "series": [{"type": "line", "data": walk["value"].round(3).tolist()}],
    }
)
st.altair_chart(
    alt.Chart(walk).mark_bar().encode(x=alt.X("value", bin=True), y="count()")
)

# Maps.
places = pd.DataFrame(
    {
        "lat": 48.65 + rng.normal(0, 0.02, points),
        "lon": -2.02 + rng.normal(0, 0.03, points),
    }
)
st.map(places)
st.pydeck_chart(
    pdk.Deck(
        initial_view_state=pdk.ViewState(latitude=48.65, longitude=-2.02, zoom=11),
        layers=[pdk.Layer("ScatterplotLayer", places, get_position="[lon, lat]")],
    )
)

# Layout.
with st.container(border=True):
    st.write("In a bordered container.")
placeholder = st.empty()
placeholder.text("Filled in later.")
st.skeleton(height=40)
counter()
if st.button("Open the dialog"):
    details()
st.caption("bench:done")
