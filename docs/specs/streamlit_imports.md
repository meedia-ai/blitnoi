# Functional specification: `import streamlit` under `blitnoi run`

| | |
|---|---|
| Source | The round of the forum review of 2026-10-01: testing the most used packages of custom components under Blitnoï ([evaluation](new_features.md#12-seventh-round-the-forum-review-of-2026-10-01)) |
| Status | Delivered on 2026-10-02: `blitnoi.runner.streamlitAlias`, on by default; the modules of Streamlit's packages of components import; `compat/run_components.py` |
| Date | 2026-10-02 |
| Baseline | Streamlit 1.68.0 |
| Policy | [Blitnoï extensions policy](extensions_policy.md), P-3: an ambient extension, on by default, with the differences it makes and the option that turns it off |

---

## 1. Summary

The packages of custom components, `streamlit-option-menu`,
`streamlit-aggrid`, `streamlit-folium` and the others, import `streamlit`.
Under `blitnoi run`, that import gave them the real Streamlit, when installed,
whose runtime serves no page: their components showed nothing, and returned
their defaults to the script; without Streamlit installed, they failed to
import. Of 19 popular packages tested, none worked.

Now `blitnoi run` makes `import streamlit` give Blitnoï, in the process that
serves the app: the packages run on the runtime that serves the page, and so
does a script that imports `streamlit` itself. The modules of Streamlit's
that these packages reach into, and that Blitnoï did not have, are mirrored as
far as they use them. 18 of the 19 packages render and answer as on
Streamlit.

## 2. Functional requirements

- **FR-1. The alias.** With `blitnoi.runner.streamlitAlias` (bool, default
  `true`, not scriptable), the server process installs a finder before any
  script runs: `import streamlit` gives the `blitnoi` package, and
  `import streamlit.<module>` gives `blitnoi.<module>`, the same module
  objects. What Blitnoï does not have raises `ModuleNotFoundError` under
  Streamlit's name.
- **FR-2. When.** `blitnoi run`, `blitnoi export`, and an `st.App` an ASGI
  server serves: wherever the server prepares its environment. Not
  `AppTest`, whose process may hold the real Streamlit for comparisons, nor a
  plain `import blitnoi`. A `streamlit` already imported in the process is
  left alone.
- **FR-3. Scripts.** A script that imports `streamlit` runs on Blitnoï; its
  `st.ext` is Blitnoï's. With the option off, such a script is refused as
  before (`streamlit-imported-under-blitnoi`), and the message names the
  option.
- **FR-4. Streamlit's modules the packages use**, mirrored with what they
  use of them:

  | Module | What it gives |
  |---|---|
  | `streamlit.runtime.metrics_util` | `gather_metrics`, which gives the function back |
  | `streamlit.runtime.scriptrunner` | `get_script_run_ctx`: the run's session, page and viewer, None outside a run; `add_script_run_ctx`, which gives the thread back |
  | `streamlit.runtime.scriptrunner_utils.script_run_context` | the same |
  | `streamlit.delta_generator` | `DeltaGenerator` |
  | `streamlit.deprecation_util` | `show_deprecation_warning`: logged, and shown with `client.showErrorDetails = "full"` |
  | `streamlit.elements.lib.form_utils` | `is_in_form`, `current_form_id` |
  | `streamlit.config` | `get_config_options`: each option's key, value, default and where it was set |
  | `streamlit.dataframe_util` | `DataFormat`, and `determine_data_format`; added with Streamlit 1.65 for the apps of its end-to-end tests, whose data mocks use it. `convert_anything_to_pandas_df`, which streamlit-pivot imports: without it, two of the three pages of Streamlit's BI dashboard demo failed (found by `bench/bench_apps.py`, 2026-11-19) |

  `blitnoi.runtime` becomes a package to hold them.

## 3. What a script can observe (P-3)

- `streamlit.__file__` and the modules' names are Blitnoï's; `streamlit
  .__version__` stays Streamlit's version, which Blitnoï answers for.
- A module of Streamlit's that Blitnoï does not mirror cannot be imported,
  where the real Streamlit, installed, would have given it: the package that
  needs it fails at import instead of failing to render. `streamlit-webrtc`
  is one: it needs Streamlit's sessions (`streamlit.runtime.app_session`).
- None of this changes a script that imports `blitnoi`, but for the packages
  it imports, which now work.

## 4. Compatibility

- **C-1.** `blitnoi.runner.streamlitAlias = false` restores the earlier
  behavior.
- **C-2.** `compat/as_streamlit.py`, which the parity comparisons run Blitnoï
  through, installs the same finder whatever the option says.
- **C-3.** The parity tests and `compat/run_e2e.py` run unchanged; two of
  Streamlit's end-to-end apps that read `get_script_run_ctx` now run, and
  give the same pages.

## 5. Verification

- `compat/run_components.py` runs 19 apps, one per package, with Streamlit and
  with `blitnoi run`, and compares in Chromium the iframes of the components,
  what each document holds, the values sent back and the exceptions: 18 the
  same, `streamlit-webrtc` different.
- `tests/test_streamlit_alias.py`: the finder, the option, the mirrored
  modules, and a component of a package that renders and answers a click.
