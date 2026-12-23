# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Native asyncio, a Blitnoï extension (docs/specs/speci_issue_8488.md): a
script that awaits at top level, the loop each session keeps, what a run
leaves on it, and the switch that turns it all off."""

import ast

import pytest

from blitnoi import _config, _magic
from blitnoi.testing.v1 import AppTest

HEADER = "import asyncio\nimport blitnoi as bn\n"


@pytest.fixture(autouse=True)
def fresh():
    yield
    _config._reset()
    _magic._compiled.clear()


def run(body):
    return AppTest.from_string(HEADER + body).run()


def test_a_script_awaits_at_top_level():
    at = run("value = await asyncio.sleep(0, 'awaited')\nbn.text(value)\n")

    assert not at.exception
    assert at.text[0].value == "awaited"


def test_await_shows_nothing_by_itself_and_magic_still_shows_a_value():
    at = run(
        "await asyncio.sleep(0, 'hidden')\nvalue = await asyncio.sleep(0, 2)\nvalue\n"
    )

    assert [element.value for element in at.markdown] == ["`2`"]


def test_a_script_without_await_compiles_as_before():
    """FR-5: the flag costs a plain script nothing, not even a byte."""
    source = b"a = 1\n\n\nasync def f():\n    await f()\n"

    with_flag = compile(
        source, "<s>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT, dont_inherit=True
    )
    without = compile(source, "<s>", "exec", dont_inherit=True)

    assert with_flag.co_code == without.co_code


def test_the_session_keeps_one_loop_across_runs():
    at = AppTest.from_string(
        HEADER + "loops = bn.session_state.setdefault('loops', set())\n"
        "loops.add(id(asyncio.get_running_loop()))\n"
        "await asyncio.sleep(0)\n"
        "bn.text(str(len(loops)))\n"
    )
    at.run()
    at.run()
    at.run()

    assert at.text[0].value == "1"


def test_two_sessions_never_share_a_loop():
    script = (
        HEADER + "await asyncio.sleep(0)\nbn.text(str(id(asyncio.get_event_loop())))\n"
    )
    first = AppTest.from_string(script).run()
    second = AppTest.from_string(script).run()

    assert first.text[0].value != second.text[0].value


def test_plain_apptest_runs_close_and_replace_their_loop():
    at = AppTest.from_string(
        HEADER + "loop = asyncio.get_event_loop()\n"
        "previous = bn.session_state.get('loop')\n"
        "bn.text(str(previous is None or previous.is_closed()))\n"
        "bn.session_state.loop = loop\n"
    )
    at.run()
    previous = at.session_state.loop
    assert previous.is_closed()
    at.run()
    assert at.text[0].value == "True"
    assert at.session_state.loop is not previous
    assert at.session_state.loop.is_closed()


def test_explicit_fragment_loop_does_not_advance_the_plain_session_loop():
    at = run(
        "loop = asyncio.get_event_loop()\n"
        "progress = []\n"
        "from blitnoi._state import current\n"
        "loop.call_soon(lambda: progress.append(current() is None))\n"
        "@bn.fragment\n"
        "async def panel(): await asyncio.sleep(0)\n"
        "asyncio.run(panel())\n"
        "bn.session_state.progress = progress\n"
        "bn.session_state.loop = loop\n"
    )
    assert not at.exception
    # Streamlit's AppTest shutdown_asyncgens drives this plain loop once at
    # teardown; the callback must not run earlier, while the run has UI access.
    assert at.session_state.progress == [True]
    assert at.session_state.loop.is_closed()


def test_a_task_the_run_never_awaited_does_not_outlive_it():
    """FR-8: what the run leaves is cancelled, and the run does not wait for
    it. A script that sleeps for a minute in a task returns at once."""
    at = run(
        "started = asyncio.ensure_future(asyncio.sleep(60))\n"
        "await asyncio.sleep(0)\n"
        "bn.session_state.task = started\n"
        "bn.text('done')\n"
    )

    assert at.text[0].value == "done"
    assert at.session_state.task.cancelled()


def test_asyncio_run_inside_an_async_script_says_what_to_write():
    """FR-7: Python's error stands, with Blitnoï's note under it."""
    at = run(
        "await asyncio.sleep(0)\npending = asyncio.sleep(0)\n"
        "try: asyncio.run(pending)\nfinally: pending.close()\n"
    )

    exception = at.exception[0]
    assert exception.value == "asyncio.run() cannot be called from a running event loop"
    assert "Use `await main()` instead of `asyncio.run(main())`" in "".join(
        exception.stack_trace
    )


def test_an_error_in_an_async_script_is_shown_like_any_other():
    at = run("await asyncio.sleep(0)\nraise ValueError('boom')\n")

    assert at.exception[0].value == "boom"


def test_the_option_puts_top_level_await_back_to_a_syntax_error():
    """FR-18: the switch P-3 requires. A script that awaits at top level no
    longer compiles, which is what the browser shows in its dialog."""
    source = b"import asyncio\nawait asyncio.sleep(0)\n"
    assert _magic.compile_script(source, "<on>") is not None

    _config._set_option("blitnoi.runner.nativeAsyncio", False, "config.toml")

    with pytest.raises(SyntaxError, match="await"):
        _magic.compile_script(source, "<off>")


def test_the_option_is_read_but_not_set_by_scripts():
    import blitnoi as bn

    assert bn.get_option("blitnoi.runner.nativeAsyncio") is True
    with pytest.raises(Exception, match=r"not scriptable|cannot be set"):
        bn.set_option("blitnoi.runner.nativeAsyncio", False)


def test_an_async_widget_callback_runs_before_the_script():
    at = AppTest.from_string(
        HEADER + "async def bump():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.session_state.n = bn.session_state.get('n', 0) + 1\n"
        "bn.button('go', on_click=bump)\n"
        "bn.text(str(bn.session_state.get('n', 0)))\n"
    )
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert at.text[0].value == "1"


def test_a_callback_is_async_by_what_it_returns():
    """FR-11: a lambda that returns a coroutine counts, which is the trap
    `inspect.iscoroutinefunction` falls into."""
    at = AppTest.from_string(
        HEADER + "async def bump():\n"
        "    bn.session_state.n = 1\n"
        "bn.button('go', on_click=lambda: bump())\n"
        "bn.text(str(bn.session_state.get('n', 0)))\n"
    )
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert at.text[0].value == "1"


def test_st_rerun_inside_an_async_callback_behaves_as_in_a_sync_one():
    at = AppTest.from_string(
        HEADER + "async def go():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.session_state.n = bn.session_state.get('n', 0) + 1\n"
        "    bn.rerun()\n"
        "bn.button('go', on_click=go)\n"
        "bn.text(str(bn.session_state.get('n', 0)))\n"
    )
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert at.text[0].value == "1"


def test_an_async_callback_shows_its_error_like_a_sync_one():
    at = AppTest.from_string(
        HEADER + "async def bad():\n"
        "    await asyncio.sleep(0)\n"
        "    raise ValueError('boom')\n"
        "bn.button('go', on_click=bad)\n"
    )
    at.run()
    at.button[0].click().run()

    assert at.exception[0].value == "boom"


def test_rerun_from_a_callback_child_task_allows_the_next_callback():
    at = AppTest.from_string(
        HEADER + "async def request_rerun(): bn.rerun()\n"
        "async def first():\n"
        "    asyncio.create_task(request_rerun())\n"
        "    await asyncio.sleep(30)\n"
        "async def second():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.session_state.done = True\n"
        "bn.checkbox('first', on_change=first)\n"
        "bn.checkbox('second', on_change=second)\n"
        "bn.text(str(bn.session_state.get('done', False)))\n"
    ).run()
    at.checkbox[0].check()
    at.checkbox[1].check()
    at.run()
    assert not at.exception
    assert at.text[0].value == "True"


def test_a_parallel_fragment_cannot_be_async():
    """FR-15: they already run concurrently on the session's loop."""
    at = AppTest.from_string(
        HEADER + "@bn.fragment(parallel=True)\n"
        "async def panel():\n"
        "    await asyncio.sleep(0)\n"
    ).run()

    assert "Async fragments cannot use `parallel=True`" in at.exception[0].value


def test_the_option_leaves_an_async_callback_alone():
    """With the extension off, a coroutine a callback returns is never run,
    as on Streamlit."""
    _config._set_option("blitnoi.runner.nativeAsyncio", False, "config.toml")
    at = AppTest.from_string(
        HEADER + "async def bump():\n"
        "    bn.session_state.n = 1\n"
        "def callback():\n"
        "    pending = bump()\n"
        "    bn.session_state.pending = pending\n"
        "    return pending\n"
        "bn.button('go', on_click=callback)\n"
        "if 'pending' in bn.session_state: bn.session_state.pending.close()\n"
        "bn.text(str(bn.session_state.get('n', 0)))\n"
    )
    at.run()
    at.button[0].click().run()

    assert at.text[0].value == "0"


def test_an_async_fragment_writes_in_the_container_it_reserved():
    """FR-13: the container is taken at the call, the body runs later."""
    at = AppTest.from_string(
        HEADER + "@bn.fragment\n"
        "async def panel(name):\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text(name)\n"
        "left, right = bn.columns(2)\n"
        "with left:\n"
        "    panel('left')\n"
        "with right:\n"
        "    panel('right')\n"
    ).run()

    assert not at.exception
    columns = at.get("column")
    assert [text.value for text in columns[0].get("text")] == ["left"]
    assert [text.value for text in columns[1].get("text")] == ["right"]


def test_an_async_fragment_the_script_awaits_runs_where_it_is_awaited():
    at = AppTest.from_string(
        HEADER + "@bn.fragment\n"
        "async def panel():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('inside')\n"
        "await panel()\n"
        "bn.text('after')\n"
    ).run()

    assert not at.exception
    assert [text.value for text in at.text] == ["inside", "after"]


def test_an_async_fragment_nobody_awaits_still_runs():
    at = AppTest.from_string(
        HEADER + "@bn.fragment\n"
        "async def panel():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('shown')\n"
        "panel()\n"
    ).run()

    assert not at.exception
    assert [text.value for text in at.text] == ["shown"]


def test_an_error_in_an_async_fragment_is_shown_like_a_sync_one():
    at = AppTest.from_string(
        HEADER + "@bn.fragment\n"
        "async def panel():\n"
        "    await asyncio.sleep(0)\n"
        "    raise ValueError('boom')\n"
        "panel()\n"
    ).run()

    assert at.exception[0].value == "boom"


def test_an_async_dialog_writes_inside_the_dialog():
    at = AppTest.from_string(
        HEADER + "@bn.dialog('Confirm')\n"
        "async def ask():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('in the dialog')\n"
        "if bn.button('open'):\n"
        "    ask()\n"
    )
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert at.text[0].value == "in the dialog"


def test_an_async_page_function_runs_to_completion_in_a_plain_script():
    at = AppTest.from_string(
        HEADER + "async def page():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('page')\n"
        "bn.navigation([bn.Page(page, title='One')]).run()\n"
        "bn.text('after')\n"
    ).run()

    assert not at.exception
    assert [text.value for text in at.text] == ["page", "after"]


@pytest.mark.parametrize("async_script", [False, True])
def test_fragments_overlap_and_keep_their_columns(async_script):
    # A rendezvous proves overlap without relying on machine speed. A serial
    # implementation times out before the third fragment can release the gate.
    at = run(
        "ready = asyncio.Event()\n"
        "arrived = []\n"
        "@bn.fragment\n"
        "async def panel(n):\n"
        "    arrived.append(n)\n"
        "    if len(arrived) == 3: ready.set()\n"
        "    await asyncio.wait_for(ready.wait(), 1)\n"
        "    await asyncio.sleep((2-n)*0.01)\n"
        "    with bn.container():\n"
        "        await asyncio.sleep(0)\n"
        "        bn.text(str(n))\n"
        "        bn.button('same label', key=str(n))\n"
        "for n, col in enumerate(bn.columns(3)):\n"
        "    with col: panel(n)\n"
        + ("await asyncio.sleep(0)\n" if async_script else "")
    )
    assert not at.exception
    assert [[t.value for t in col.get("text")] for col in at.get("column")] == [
        ["0"],
        ["1"],
        ["2"],
    ]
    assert len(at.button) == 3


def test_user_tasks_keep_their_container_stack_across_awaits():
    at = run(
        "left, right = bn.columns(2)\n"
        "async def panel(col, name):\n"
        "    with col:\n"
        "        await asyncio.sleep(0)\n"
        "        bn.text(name)\n"
        "await asyncio.gather(panel(left, 'left'), panel(right, 'right'))\n"
    )
    assert not at.exception
    assert [[t.value for t in col.get("text")] for col in at.get("column")] == [
        ["left"],
        ["right"],
    ]


def test_plain_fragment_explicit_asyncio_run_keeps_streamlit_placement():
    at = run(
        "@bn.fragment\n"
        "async def panel():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('outside')\n"
        "    return 42\n"
        "bn.write(asyncio.run(panel()))\n"
    )
    assert not at.exception
    assert at.text[0].value == "outside"
    assert at.markdown[0].value == "`42`"
    assert not at.get("flex_container")[0].get("text")


@pytest.mark.parametrize("awaited", [False, True])
def test_async_streams_reserve_their_place_and_return_mixed_chunks(awaited):
    at = run(
        "async def chunks():\n"
        "    try:\n"
        "        await asyncio.sleep(0)\n"
        "        yield 'hello '\n"
        "        yield 'world'\n"
        "        yield 7\n"
        "        yield 'end'\n"
        "    finally: bn.session_state.closed = True\n"
        "task = bn.write_stream(chunks(), cursor='|')\n"
        "bn.text('after')\n"
        + (
            "bn.session_state.result = await task\n"
            if awaited
            else "await asyncio.sleep(0)\n"
        )
    )
    assert not at.exception
    assert at.session_state.closed
    assert [t.value for t in at.markdown] == ["hello world", "`7`", "end"]
    if awaited:
        assert at.session_state.result == ["hello world", 7, "end"]


def test_plain_stream_uses_session_loop_only_with_option():
    for option in (False, True):
        _config._set_option("blitnoi.runner.currentEventLoop", option, "config.toml")
        at = run(
            "session_loop = asyncio.get_event_loop()\n"
            "async def chunks():\n"
            "    yield str(asyncio.get_running_loop() is session_loop)\n"
            "bn.text(bn.write_stream(chunks()))\n"
        )
        assert not at.exception
        assert at.text[0].value == str(option)


def test_async_generator_is_closed_on_stop():
    at = run(
        "async def chunks():\n"
        "    try:\n"
        "        yield 'first'\n"
        "        bn.stop()\n"
        "    finally: bn.session_state.closed = True\n"
        "await bn.write_stream(chunks())\n"
        "bn.text('unreachable')\n"
    )
    assert not at.exception
    assert at.session_state.closed
    assert not at.text


def test_stop_in_an_unawaited_task_stops_the_run_without_task_error(caplog):
    at = run(
        "async def stop():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.stop()\n"
        "async def sibling():\n"
        "    try: await asyncio.sleep(30)\n"
        "    finally: bn.session_state.cleaned = True\n"
        "asyncio.create_task(stop())\n"
        "asyncio.create_task(sibling())\n"
        "await asyncio.sleep(30)\n"
        "bn.text('unreachable')\n"
    )
    assert not at.exception
    assert not at.text
    assert at.session_state.cleaned
    assert "exception was never retrieved" not in caplog.text


def test_stop_does_not_start_unawaited_fragments():
    at = run(
        "@bn.fragment\n"
        "async def panel():\n"
        "    bn.session_state.unexpected = True\n"
        "panel()\n"
        "bn.stop()\n"
    )
    assert not at.exception
    assert "unexpected" not in at.session_state


def test_apptest_timeout_interrupts_an_await_and_closes_its_loop():
    import time

    at = AppTest.from_string(
        HEADER + "bn.session_state.loop = asyncio.get_running_loop()\n"
        "try: await asyncio.sleep(30)\n"
        "finally: bn.session_state.cleaned = True\n"
    )
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        at.run(timeout=0.2)
    assert time.monotonic() - started < 1
    # Timeout interrupts UI/state writes too, so inspect the loop directly.
    from blitnoi import _runner

    loop = _runner._event_loops[at._session.session_id]
    assert not __import__("asyncio").all_tasks(loop)
    at._session.close()
    assert loop.is_closed()


def test_apptest_accepts_an_async_function():
    async def app():
        import asyncio

        import blitnoi as bn

        value = await asyncio.sleep(0, result="async function")
        bn.text(value)

    at = AppTest.from_function(app).run()
    assert not at.exception
    assert at.text[0].value == "async function"


def test_async_page_file_inside_async_entrypoint(tmp_path):
    (tmp_path / "page.py").write_text(
        HEADER + "await asyncio.sleep(0)\nbn.text('page')\n", encoding="utf-8"
    )
    app = tmp_path / "app.py"
    app.write_text(
        HEADER + "await bn.navigation([bn.Page('page.py')]).run()\nbn.text('after')\n",
        encoding="utf-8",
    )
    at = AppTest.from_file(app).run()
    assert not at.exception
    assert [t.value for t in at.text] == ["page", "after"]


def test_unawaited_async_page_warns_once(caplog):
    at = run(
        "async def home():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('page')\n"
        "bn.navigation([bn.Page(home, title='Unawaited page')]).run()\n"
        "await asyncio.sleep(0)\n"
    )
    at.run()
    assert not at.exception
    assert caplog.text.count("was not awaited;") == 1


def test_async_dialog_returns_a_task():
    at = run(
        "@bn.dialog('Async')\n"
        "async def dialog():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('dialog')\n"
        "await dialog()\n"
    )
    assert not at.exception
    assert at.text[0].value == "dialog"


def test_gathered_async_page_does_not_warn(caplog):
    at = run(
        "async def gathered_home():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('page')\n"
        "await asyncio.gather(bn.navigation([bn.Page(gathered_home)]).run())\n"
    )
    assert not at.exception
    assert at.text[0].value == "page"
    assert "was not awaited;" not in caplog.text


def test_concurrent_sessions_and_reruns_keep_their_own_loop():
    from concurrent.futures import ThreadPoolExecutor

    script = HEADER + (
        "loop = asyncio.get_running_loop()\n"
        "saved = bn.session_state.setdefault('loop', loop)\n"
        "await asyncio.sleep(0.01)\n"
        "bn.text(str(saved is loop))\n"
    )
    sessions = [AppTest.from_string(script) for _ in range(20)]
    try:
        with ThreadPoolExecutor(max_workers=20) as pool:
            for _ in range(3):
                list(pool.map(lambda at: at.run(), sessions))
        assert all(not at.exception and at.text[0].value == "True" for at in sessions)
        assert len({id(at.session_state.loop) for at in sessions}) == 20
        assert _config.get_option("global.appTest") is False
    finally:
        for at in sessions:
            if at._session is not None:
                at._session.close()


def test_cached_http_client_survives_ten_reruns():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    at = AppTest.from_string(
        HEADER + "import httpx\n"
        "@bn.cache_resource(scope='session')\n"
        "def client(): return httpx.AsyncClient()\n"
        f"response = await client().get('http://127.0.0.1:{server.server_port}')\n"
        "bn.text(response.text)\n"
        "bn.session_state.client = client()\n"
    )
    try:
        for _ in range(10):
            at.run()
            assert not at.exception
            assert at.text[0].value == "ok"
    finally:
        if at._session is not None:
            from blitnoi import _runner

            loop = _runner._event_loops[at._session.session_id]
            loop.run_until_complete(at.session_state.client.aclose())
            at._session.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_session_shutdown_closes_async_generators():
    at = run(
        "closed = []\n"
        "async def source():\n"
        "    try: yield 1\n"
        "    finally: closed.append(True)\n"
        "bn.session_state.closed = closed\n"
        "bn.session_state.source = source()\n"
        "await bn.session_state.source.__anext__()\n"
    )
    closed = at.session_state.closed
    at._session.close()
    assert closed == [True]


def test_a_completed_page_task_cannot_be_awaited_on_a_foreign_loop():
    at = run(
        "async def page(): await asyncio.sleep(0)\n"
        "task = bn.navigation([bn.Page(page)]).run()\n"
        "await task\n"
        "bn.session_state.task = task\n"
    )
    import asyncio

    async def foreign():
        await at.session_state.task

    with pytest.raises(Exception, match="belongs to the session's event loop") as error:
        asyncio.run(foreign())
    assert error.value.error_id == "async-awaitable-foreign-loop"


def test_parallel_fragment_refuses_coroutines_returned_by_sync_functions():
    at = run(
        "async def body(): await asyncio.sleep(0)\n"
        "@bn.fragment(parallel=True)\n"
        "def panel(): return body()\n"
        "panel()\n"
    )
    assert "Async fragments cannot use `parallel=True`" in at.exception[0].value


def test_async_stream_supports_general_async_iterables():
    at = run(
        "class Source:\n"
        "    def __aiter__(self):\n"
        "        async def chunks():\n"
        "            yield 'ok'\n"
        "        return chunks()\n"
        "bn.text(await bn.write_stream(Source()))\n"
    )
    assert not at.exception
    assert at.text[0].value == "ok"


def test_async_page_uses_the_page_hash_for_elements_and_widgets():
    at = run(
        "async def page():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.button('page button', key='page-key')\n"
        "pg = bn.navigation([bn.Page(page)])\n"
        "await pg.run()\n"
    )
    assert not at.exception
    from blitnoi._navigation import _calc_hash

    messages = [
        message
        for message in at._last_messages
        if message.HasField("delta")
        and message.delta.HasField("new_element")
        and message.delta.new_element.HasField("button")
    ]
    assert len(messages) == 1
    assert messages[0].metadata.active_script_hash == _calc_hash("page")


def test_tasks_created_while_settling_are_also_settled():
    at = run(
        "@bn.fragment\n"
        "async def child():\n"
        "    await asyncio.sleep(0)\n"
        "    bn.text('child')\n"
        "@bn.fragment\n"
        "async def parent():\n"
        "    await asyncio.sleep(0)\n"
        "    child()\n"
        "parent()\n"
    )
    assert not at.exception
    assert at.text[0].value == "child"


@pytest.mark.parametrize("native", [False, True])
def test_stream_inside_running_code_supports_callable_chunks(native):
    source = (
        "async def chunks():\n"
        "    yield 'before'\n"
        "    yield lambda: bn.text('callback')\n"
        "    yield 'after'\n"
        "async def main():\n"
        "    await bn.write_stream(chunks())\n"
    )
    at = run(source + ("await main()\n" if native else "asyncio.run(main())\n"))
    assert not at.exception
    assert at.text[0].value == "callback"
    container = at.get("flex_container")[0]
    assert [t.value for t in container.get("markdown")] == ["before", "after"]
    assert [t.value for t in container.get("text")] == ["callback"]


def test_task_error_the_script_catches_is_not_raised_again_at_settlement():
    at = run(
        "async def page(): raise ValueError('caught')\n"
        "try: await bn.navigation([bn.Page(page)]).run()\n"
        "except ValueError: bn.text('recovered')\n"
    )
    assert not at.exception
    assert at.text[0].value == "recovered"


def test_plain_stream_supports_general_async_iterables():
    at = run(
        "class Source:\n"
        "    def __aiter__(self):\n"
        "        async def chunks(): yield 'ok'\n"
        "        return chunks()\n"
        "bn.text(bn.write_stream(Source()))\n"
    )
    assert not at.exception
    assert at.text[0].value == "ok"
