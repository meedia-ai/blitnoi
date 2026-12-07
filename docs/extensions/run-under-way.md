# A run under way

While a script reruns, Streamlit keeps what the last run showed until the
new run sends something in its place, and fades it after half a second
([specification](../specs/speci_issue_10126.md)). That is right for what comes
back, and wrong for what does not: the extra widgets of a longer step, the
paragraphs of a longer answer stay on the page, greyed out, until the run
ends.

`bn.ext.end()` ends a container: what the last runs showed after the place
it is called at goes from the page at once.

```python
with st.chat_message("assistant"):
    for paragraph in answer:
        st.write(paragraph)
    bn.ext.end()  # a longer answer's extra paragraphs go now
sources = look_up_sources()  # slow: nothing stale meanwhile
```

- **Which container.** The one the next command would write to: the
  innermost `with` block, or the main area. `bn.ext.end(st.sidebar)`,
  `bn.ext.end(column)`, `bn.ext.end(tab)` name one.
- **What it costs.** An empty element for each place to clear, which the
  browser shows as nothing. The server counts the places each container
  took in the session's last runs: a full run that reached its end gives
  the count, as the browser then drops what that run did not send again.
- **Call it last.** What the script writes to the container afterwards goes
  after the places it cleared: a widget written there moves, and the
  browser makes it again.
- **What it does not do.** The first run of a session has nothing to clear,
  and a placeholder, `st.empty()`, holds one element: ending it does
  nothing.

The fading itself and the toolbar's indicator are options:

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.ui.staleOpacity` | `STREAMLIT_BLITNOI_UI_STALE_OPACITY` | `0.33` |
| `blitnoi.ui.staleDelay` | `STREAMLIT_BLITNOI_UI_STALE_DELAY` | `0.5` |
| `blitnoi.ui.runningIndicator` | `STREAMLIT_BLITNOI_UI_RUNNING_INDICATOR` | `"running-man"` |

- `staleOpacity`, from 0 to 1: `1` keeps stale elements as they are,
  which suits an app whose reruns are quick or show the same elements.
- `staleDelay`, in seconds: when the fade starts; it lasts a second.
- `runningIndicator`: `"spinner"`, a ring in the icon's color, which turns
  slower for a viewer who asks for less motion, or `"none"`, which hides
  the icon and keeps the Stop button.

They are a style of the page, set for every session; with the defaults, the
page is Streamlit's. The fading reads two custom properties,
`--blitnoi-stale-opacity` and `--blitnoi-stale-transition`, through a patch of
the bundle's stale style, which falls back to Streamlit's values without
them.
