# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
import sys
from importlib.metadata import version

import pytest

import blitnoi
from blitnoi import _blitnoi


def test_native_module_version_matches_package_metadata():
    assert _blitnoi.__version__ == version("blitnoi")


def test_version_is_streamlit_s():
    """Apps check `st.__version__`: it is that of the Streamlit whose API
    Blitnoï has, the release the parity tests run."""
    pytest.importorskip("streamlit")
    assert blitnoi.__version__ == version("streamlit")


def test_runtime_exists_while_app_tests_run():
    """As Streamlit's AppTest mocks its runtime while the script runs."""
    from blitnoi import runtime
    from blitnoi.testing.v1 import AppTest

    app = AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi import runtime\n"
        "bn.text(repr(runtime.exists()))\n"
    ).run()

    assert app.text[0].value == "True"
    assert not runtime.exists()


def test_runtime_does_not_exist_in_plain_python():
    result = subprocess.run(
        [sys.executable, "-c", "from blitnoi import runtime; print(runtime.exists())"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split() == ["False"]


def _matplotlib_backend_after_importing(package: str) -> list[str]:
    env = {key: value for key, value in os.environ.items() if key != "MPLBACKEND"}
    code = (
        f"import {package}\n"
        "import os, matplotlib\n"
        "print(os.environ.get('MPLBACKEND'), matplotlib.get_backend())"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.split()


def test_import_sets_the_matplotlib_backend_as_streamlit_does():
    pytest.importorskip("streamlit")
    # Scripts run on a thread that is not the main thread, where Matplotlib's
    # GUI backends fail: as Streamlit, Blitnoï chooses Agg when it is imported.
    expected = _matplotlib_backend_after_importing("streamlit")
    assert expected == ["Agg", "Agg"]
    assert _matplotlib_backend_after_importing("blitnoi") == expected


@pytest.mark.parametrize(
    "name",
    [
        "buton",  # A typo.
        "sesion_state",
        "colum_config",  # A namespace.
        "conection",  # Loaded when first used.
        "cache",  # Removed, with two successors.
        "experimental_rerun",
        "beta_columns",
        "bokeh_chart",  # Removed, for a component.
        "input",  # The input widgets.
        "not_a_command",  # Close to nothing.
        "_private",
    ],
)
def test_unknown_names_suggest_as_streamlit_does(name):
    """As in Streamlit 1.66, with `blitnoi` as the module named."""
    streamlit = pytest.importorskip("streamlit")

    with pytest.raises(AttributeError) as ours:
        getattr(blitnoi, name)
    with pytest.raises(AttributeError) as theirs:
        getattr(streamlit, name)

    assert str(ours.value) == str(theirs.value).replace(
        "module 'streamlit'", "module 'blitnoi'", 1
    )
    assert ours.value.name == name
    assert ours.value.obj is blitnoi


def test_unknown_names_do_not_break_hasattr_or_lazy_names():
    assert not hasattr(blitnoi, "buton")
    assert hasattr(blitnoi, "connection")
    with pytest.raises(ImportError, match="buton"):
        exec("from blitnoi import buton", {})


def test_probing_unknown_names_imports_nothing():
    """Streamlit 1.66 (#17311): `hasattr` and `getattr` with a default build
    no message, so they import nothing, which changed `sys.modules` while
    code iterated over it."""
    probe = (
        "import sys, blitnoi\n"
        "before = set(sys.modules)\n"
        "assert not hasattr(blitnoi, 'buton')\n"
        "assert getattr(blitnoi, 'sesion_state', None) is None\n"
        "print(sorted(set(sys.modules) - before))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"
