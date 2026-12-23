# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The lifespan of an `st.App` under `blitnoi run`: its thread, and how
long its exit may hold the server up."""

import asyncio
import contextlib
import logging

from blitnoi import _app
from blitnoi._app import App


def test_the_lifespan_s_exit_does_not_hold_the_server_up(tmp_path, monkeypatch, caplog):
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    entered, exits = [], asyncio.Event

    @contextlib.asynccontextmanager
    async def lifespan(app):
        entered.append(app)
        yield {"pool": "open"}  # noqa: RUF075 (the test is about a close that never returns)
        # A pool whose close never returns.
        await exits().wait()

    app = App(tmp_path / "main.py", lifespan=lifespan)
    monkeypatch.setattr(_app.LifespanThread, "STOP_TIMEOUT", 0.2)
    thread = _app.LifespanThread(app)
    thread.start()
    assert entered == [app]
    assert app._state["pool"] == "open"

    with caplog.at_level(logging.WARNING, logger="blitnoi._app"):
        thread.stop()

    assert "did not finish in 0.2 seconds: exiting without it" in caplog.text


def test_a_lifespan_that_exits_is_waited_for_and_its_loop_closed(tmp_path):
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    exited = []

    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield  # noqa: RUF075 (an exit the test checks runs after a clean stop)
        exited.append(True)

    thread = _app.LifespanThread(App(tmp_path / "main.py", lifespan=lifespan))
    thread.start()
    thread.stop()

    assert exited == [True]
    assert thread._loop.is_closed()
