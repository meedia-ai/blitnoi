# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Functional gates of the session protocol specification (section 9) that
the browser can observe: event identity under rapid input, capture of
submitted values, chat input, an interrupted run, idle connections, the
command rate bound and rolling back to Streamlit's protocol."""

import os
import sys
import time
from pathlib import Path

import pytest
from server_utils import free_port, server

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)
pytestmark = pytest.mark.skipif(
    not (FRONTEND / "index.html").is_file(), reason="build the session frontend first"
)


def command(script: Path, port: int, extra: list[str] = ()):
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        *extra,
    ]
    return [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})"
        ),
    ]


COUNTER = """import blitnoi as st
st.session_state.setdefault("count", 0)
def clicked():
    st.session_state.count += 1
st.button("Increment", on_click=clicked)
st.text(f"COUNT={st.session_state.count}")
"""


def test_two_rapid_clicks_are_two_events(tmp_path):
    """Two admitted clicks on the same button remain two events, not one
    coalesced rerun (S-19)."""
    script = tmp_path / "app.py"
    script.write_text(COUNTER, encoding="utf-8")
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        page.wait_for_timeout(300)
        button = page.get_by_role("button", name="Increment", exact=True)
        button.dispatch_event("click")
        button.dispatch_event("click")
        expect(page.get_by_text("COUNT=2", exact=True)).to_be_visible(timeout=15000)


def test_a_submitted_value_is_not_changed_by_later_typing(tmp_path):
    """Submitting "Alice" then typing "Bob" executes the submission with
    "Alice": the command's bytes are captured at submission (S-19, S-24)."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
name = st.text_input("Name")
if st.button("Submit"):
    st.session_state.submitted = name
st.text(f"SUBMITTED={st.session_state.get('submitted')} NAME={name}")
""",
        encoding="utf-8",
    )
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("SUBMITTED=None NAME=", exact=True)).to_be_visible(
            timeout=30000
        )
        field = page.get_by_role("textbox", name="Name")
        field.fill("Alice")
        page.get_by_role("button", name="Submit", exact=True).click()
        field.fill("Bob")
        expect(
            page.get_by_text("SUBMITTED=Alice NAME=Alice", exact=True)
        ).to_be_visible(timeout=15000)
        expect(field).to_have_value("Bob")
        field.press("Enter")
        expect(page.get_by_text("SUBMITTED=Alice NAME=Bob", exact=True)).to_be_visible()


def test_chat_input_delivers_each_message_once(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.setdefault("messages", [])
if prompt := st.chat_input("Say something"):
    st.session_state.messages.append(prompt)
st.text("MESSAGES=" + ",".join(st.session_state.messages))
""",
        encoding="utf-8",
    )
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("MESSAGES=", exact=True)).to_be_visible(timeout=30000)
        box = page.get_by_role("textbox", name="Say something")
        box.fill("hello")
        box.press("Enter")
        expect(page.get_by_text("MESSAGES=hello", exact=True)).to_be_visible(
            timeout=15000
        )
        box.fill("again")
        box.press("Enter")
        expect(page.get_by_text("MESSAGES=hello,again", exact=True)).to_be_visible(
            timeout=15000
        )
        page.wait_for_timeout(500)
        expect(page.get_by_text("MESSAGES=hello,again", exact=True)).to_be_visible()


def test_rerun_halfway_leaves_the_rest_until_a_successful_run(tmp_path):
    """`st.rerun()` halfway through a script leaves the elements it did not
    reach in place; the next successful run replaces and cleans them."""
    script = tmp_path / "app.py"
    script.write_text(
        """import time
import blitnoi as st
st.session_state.setdefault("n", 0)
if st.button("Go"):
    st.session_state.n += 1
    st.session_state.interrupt = True
st.text(f"A{st.session_state.n}")
if st.session_state.pop("interrupt", False):
    st.text("HALF")
    st.session_state.after = True
    st.rerun()
if st.session_state.pop("after", False):
    time.sleep(1.5)
st.text(f"B{st.session_state.n}")
st.text(f"C{st.session_state.n}")
""",
        encoding="utf-8",
    )
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("C0", exact=True)).to_be_visible(timeout=30000)
        page.get_by_role("button", name="Go", exact=True).click()
        # The interrupted run wrote A1 and HALF (over B0); C0 stays until the
        # next run, which is still sleeping, finishes successfully.
        expect(page.get_by_text("HALF", exact=True)).to_be_visible(timeout=15000)
        expect(page.get_by_text("A1", exact=True)).to_be_visible()
        expect(page.get_by_text("C0", exact=True)).to_be_visible()
        expect(page.get_by_text("B0", exact=True)).to_have_count(0)
        expect(page.get_by_text("C1", exact=True)).to_be_visible(timeout=15000)
        expect(page.get_by_text("B1", exact=True)).to_be_visible()
        expect(page.get_by_text("HALF", exact=True)).to_have_count(0)
        expect(page.get_by_text("C0", exact=True)).to_have_count(0)


def test_an_idle_connection_exchanges_no_feedback_frames(tmp_path):
    """ACKs and heartbeats do not create command or update feedback loops: an
    idle page exchanges at most heartbeats (S-13)."""
    script = tmp_path / "app.py"
    script.write_text(COUNTER, encoding="utf-8")
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        frames = []
        page.on(
            "websocket",
            lambda socket: (
                socket.on(
                    "framesent", lambda f: frames.append(("sent", time.monotonic()))
                ),
                socket.on(
                    "framereceived",
                    lambda f: frames.append(("received", time.monotonic())),
                ),
            ),
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        page.get_by_role("button", name="Increment", exact=True).click()
        expect(page.get_by_text("COUNT=1", exact=True)).to_be_visible()
        page.wait_for_timeout(1000)
        start = time.monotonic()
        page.wait_for_timeout(4000)
        idle = [f for f in frames if f[1] >= start]
        assert len(idle) <= 4, idle


def test_an_event_flood_is_bounded_without_losing_commands(tmp_path):
    """Commands beyond the rate wait on the socket and all execute (S-20);
    the server counts the delays."""
    script = tmp_path / "app.py"
    script.write_text(COUNTER, encoding="utf-8")
    port = free_port()
    extra = ["--blitnoi.protocol.commandRatePerSec", "20"]
    with (
        server(command(script, port, extra=extra), port),
        sync_playwright() as playwright,
    ):
        page = playwright.chromium.launch().new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        page.wait_for_timeout(300)
        button = page.get_by_role("button", name="Increment", exact=True)
        for _ in range(100):
            button.dispatch_event("click")
        expect(page.get_by_text("COUNT=100", exact=True)).to_be_visible(timeout=60000)
        metrics = page.request.get(f"http://127.0.0.1:{port}/_stcore/metrics").text()
        delayed = [
            line for line in metrics.splitlines() if 'event="rate_delayed"' in line
        ]
        assert delayed, delayed
        assert not delayed[0].endswith(" 0"), delayed


def test_a_snapshot_installs_over_a_pending_local_edit_without_losing_it(tmp_path):
    """Snapshot installation preserves later pending local edits (S-23): with
    the replay log expiring at once, every reconnection takes a snapshot, and
    text typed but not submitted before the connection dropped stays."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
name = st.text_input("Name")
st.text(f"NAME={name}")
""",
        encoding="utf-8",
    )
    port = free_port()
    extra = ["--blitnoi.protocol.logAgeMs", "0"]
    with (
        server(command(script, port, extra=extra), port),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        # The page's WebSockets pass through a proxy the test can cut.
        servers = []

        def proxy(route):
            upstream = route.connect_to_server()
            servers.append(upstream)
            route.on_message(upstream.send)
            upstream.on_message(route.send)

        page.route_web_socket("**/_blitnoi/session*", proxy)
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("NAME=", exact=True)).to_be_visible(timeout=30000)
        field = page.get_by_role("textbox", name="Name")
        field.fill("Ada")
        field.press("Enter")
        expect(page.get_by_text("NAME=Ada", exact=True)).to_be_visible()
        # A pending edit, then the connection drops.
        field.fill("Ada Lovelace")
        assert servers, "the WebSocket went through the proxy"
        servers[0].close()
        # Reconnected, with a snapshot (the log expired): the page is intact
        # and so is the edit; submitting it runs the script with it.
        expect(page.get_by_test_id("stStatusWidget")).to_be_hidden(timeout=30000)
        page.wait_for_timeout(1500)
        expect(page.get_by_text("NAME=Ada", exact=True)).to_be_visible()
        expect(field).to_have_value("Ada Lovelace")
        field.press("Enter")
        expect(page.get_by_text("NAME=Ada Lovelace", exact=True)).to_be_visible(
            timeout=15000
        )
        metrics = page.request.get(f"http://127.0.0.1:{port}/_stcore/metrics").text()
        assert 'event="welcomed"} 2' in metrics, metrics
        browser.close()


def test_a_duplicated_tab_cannot_take_the_first_tab_s_session(tmp_path):
    """A distinct live tab, including duplicated tab storage, starts its own
    session instead of taking the first one (S-32)."""
    script = tmp_path / "app.py"
    script.write_text(COUNTER, encoding="utf-8")
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        first = context.new_page()
        first.goto(f"http://127.0.0.1:{port}/")
        expect(first.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        first.get_by_role("button", name="Increment", exact=True).click()
        expect(first.get_by_text("COUNT=1", exact=True)).to_be_visible()
        storage = first.evaluate("JSON.stringify(Object.entries(sessionStorage))")
        # A second tab whose tab-local storage is a copy of the first's, as
        # a browser duplicating a tab does.
        second = context.new_page()
        second.add_init_script(
            f"for (const [k, v] of JSON.parse({storage!r})) sessionStorage.setItem(k, v)"
        )
        second.goto(f"http://127.0.0.1:{port}/")
        expect(second.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        # The first tab still owns its session: it keeps working, unchanged.
        first.get_by_role("button", name="Increment", exact=True).click()
        expect(first.get_by_text("COUNT=2", exact=True)).to_be_visible()
        second.get_by_role("button", name="Increment", exact=True).click()
        expect(second.get_by_text("COUNT=1", exact=True)).to_be_visible()
        expect(first.get_by_text("COUNT=2", exact=True)).to_be_visible()
        metrics = first.request.get(f"http://127.0.0.1:{port}/_stcore/metrics").text()
        assert "blitnoi_protocol_sessions 2" in metrics, metrics
        browser.close()


def test_fragment_and_form_validation_work_after_the_runtime_is_rebuilt(tmp_path):
    """With the runtime lost, the page renders while readiness is rebuilt and
    the first fragment run and form validation after readiness work (S-25)."""
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.setdefault("frag", 0)
st.session_state.setdefault("saved", None)
@st.fragment
def counter():
    if st.button("Frag"):
        st.session_state.frag += 1
    st.text(f"FRAG={st.session_state.frag}")
counter()
with st.form("f"):
    age = st.number_input("Age", min_value=0, value=None, placeholder="required")
    if st.form_submit_button("Save"):
        if age is None:
            st.error("This field is required.")
        else:
            st.session_state.saved = age
st.text(f"SAVED={st.session_state.saved}")
""",
        encoding="utf-8",
    )
    port = free_port()
    extra = [
        "--blitnoi.sessions.backend", "store",
        "--blitnoi.sessions.evictAfter", "0.1",
        "--blitnoi.sessions.disconnectedTtl", "120",
        "--blitnoi.sessions.namespace", "gates-browser",
    ]  # fmt: skip
    store = tmp_path / "store"
    store.mkdir()
    env = {
        **os.environ,
        "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": store.as_uri(),
        "STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY": "k" * 40,
    }
    with sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        with server(command(script, port, extra=extra), port, env=env):
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("FRAG=0", exact=True)).to_be_visible(timeout=30000)
            page.get_by_role("button", name="Frag", exact=True).click()
            expect(page.get_by_text("FRAG=1", exact=True)).to_be_visible()
            # Away long enough for eviction, then back: the page is restored
            # and the runtime rebuilt from the checkpoint.
            page.goto("about:blank")
            deadline = time.monotonic() + 10
            while (
                not list(store.rglob("session-v1-data/*"))
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("FRAG=1", exact=True)).to_be_visible(timeout=30000)
            page.get_by_role("button", name="Frag", exact=True).click()
            expect(page.get_by_text("FRAG=2", exact=True)).to_be_visible(timeout=30000)
            page.get_by_role("button", name="Save", exact=True).click()
            expect(page.get_by_text("This field is required.")).to_be_visible(
                timeout=15000
            )
            page.get_by_role("spinbutton", name="Age").fill("36")
            page.get_by_role("button", name="Save", exact=True).click()
            expect(page.get_by_text("SAVED=36", exact=True)).to_be_visible(
                timeout=15000
            )


def test_two_signed_in_users_in_one_browser_keep_their_own_sessions(tmp_path):
    """Different signed-in users in one browser, on the protocol path: each
    page shows its own viewer and keeps its own session (S-27, section 9)."""
    pytest.importorskip("itsdangerous")
    import subprocess

    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
st.session_state.setdefault("count", 0)
if st.button("Increment"):
    st.session_state.count += 1
st.text(f"USER={st.user.name} COUNT={st.session_state.count}")
""",
        encoding="utf-8",
    )
    flags = [
        "--blitnoi.auth.providers", "password",
        "--blitnoi.auth.required", "true",
        "--blitnoi.users.hashMemory", "8192",
        "--blitnoi.users.hashTime", "1",
    ]  # fmt: skip
    env = {**os.environ, "STREAMLIT_SERVER_COOKIE_SECRET": "b" * 40}
    password = "a passphrase typed in a browser"
    for user, name in (("alice", "Alice"), ("bob", "Bob")):
        added = subprocess.run(
            [sys.executable, "-m", "blitnoi", "auth", "--script", str(script), "user", "add",
             user, "--name", name, *flags],
            input=f"{password}\n{password}\n", capture_output=True, text=True, env=env,
            timeout=120, check=False,
        )  # fmt: skip
        assert added.returncode == 0, added.stderr
    port = free_port()
    with (
        server(command(script, port, extra=flags), port, env=env),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        pages = {}
        for user, name in (("alice", "Alice"), ("bob", "Bob")):
            # One browser, two profiles (cookie jars), as two signed-in users.
            page = browser.new_context().new_page()
            page.goto(f"http://localhost:{port}/")
            page.get_by_label("Username").fill(user)
            page.get_by_label("Password").fill(password)
            page.get_by_role("button", name="Sign in").click()
            expect(page.get_by_text(f"USER={name} COUNT=0", exact=True)).to_be_visible(
                timeout=30000
            )
            pages[name] = page
        pages["Alice"].get_by_role("button", name="Increment", exact=True).click()
        expect(
            pages["Alice"].get_by_text("USER=Alice COUNT=1", exact=True)
        ).to_be_visible()
        expect(pages["Bob"].get_by_text("USER=Bob COUNT=0", exact=True)).to_be_visible()
        pages["Bob"].reload()
        expect(pages["Bob"].get_by_text("USER=Bob COUNT=0", exact=True)).to_be_visible(
            timeout=30000
        )
        pages["Bob"].get_by_role("button", name="Increment", exact=True).click()
        expect(pages["Bob"].get_by_text("USER=Bob COUNT=1", exact=True)).to_be_visible()
        expect(
            pages["Alice"].get_by_text("USER=Alice COUNT=1", exact=True)
        ).to_be_visible()
        browser.close()


def reconnection_storm(tmp_path, extra, cuts=10):
    script = tmp_path / "app.py"
    script.write_text(COUNTER, encoding="utf-8")
    port = free_port()
    with (
        server(command(script, port, extra=extra), port),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        page = browser.new_context().new_page()
        servers = []

        def proxy(route):
            upstream = route.connect_to_server()
            servers.append(upstream)
            route.on_message(upstream.send)
            upstream.on_message(route.send)

        page.route_web_socket("**/_blitnoi/session*", proxy)
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        button = page.get_by_role("button", name="Increment", exact=True)
        for cut in range(cuts):
            button.click()
            expect(page.get_by_text(f"COUNT={cut + 1}", exact=True)).to_be_visible(
                timeout=15000
            )
            servers[-1].close()
            page.wait_for_timeout(150)
        expect(page.get_by_test_id("stStatusWidget")).to_be_hidden(timeout=30000)
        button.click()
        expect(page.get_by_text(f"COUNT={cuts + 1}", exact=True)).to_be_visible(
            timeout=15000
        )
        metrics = page.request.get(f"http://127.0.0.1:{port}/_stcore/metrics").text()
        browser.close()
    counts = {}
    for line in metrics.splitlines():
        if line.startswith("blitnoi_protocol_connections_total{"):
            label, value = line.split("} ")
            counts[label.split('"')[1]] = int(value)
    return counts


def test_a_reconnection_storm_replays_the_log_and_keeps_the_session(tmp_path):
    """Ten connection drops in quick succession: every reconnection is
    welcomed, the retained log replays the gap without a snapshot, and the
    session keeps counting (R-12, R-13)."""
    counts = reconnection_storm(tmp_path, [])
    assert counts.get("welcomed") == 11, counts
    assert counts.get("snapshot_transfer", 0) == 0, counts
    assert counts.get("rejected", 0) == 0, counts
    assert counts.get("ack_timeout", 0) == 0, counts


def test_a_short_log_makes_reconnections_take_snapshots(tmp_path):
    """With the replay log expiring at once, the same storm takes a snapshot
    on every reconnection and loses nothing (R-13)."""
    counts = reconnection_storm(tmp_path, ["--blitnoi.protocol.logAgeMs", "0"])
    assert counts.get("welcomed") == 11, counts
    # The log expires on the server's tick, so reconnections within one tick
    # still replay; at least some of the storm took snapshots, nothing was lost.
    assert counts.get("snapshot_transfer", 0) >= 1, counts


def test_a_slow_browser_converges_within_bounded_memory(tmp_path):
    """Continuous state updates to a slow browser converge within bounded
    memory (R-12): a script rerunning itself every 50 ms with 300 texts, a
    browser throttled eightfold, then the stream stops and the page shows
    the last run with the server's accounted memory back where it was."""
    script = tmp_path / "app.py"
    script.write_text(
        """import time
import blitnoi as st
st.session_state.setdefault("n", 0)
st.session_state.n += 1
for i in range(300):
    st.text(f"Line {i} of run {st.session_state.n}")
st.text(f"RUN={st.session_state.n}")
if st.session_state.n < 60:
    time.sleep(0.05)
    st.rerun()
st.text("CONVERGED")
""",
        encoding="utf-8",
    )
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        context.new_cdp_session(page).send(
            "Emulation.setCPUThrottlingRate", {"rate": 8}
        )
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("CONVERGED", exact=True)).to_be_visible(timeout=120000)
        expect(page.get_by_text("RUN=60", exact=True)).to_be_visible()
        expect(page.get_by_text("Line 299 of run 60", exact=True)).to_be_visible()
        assert page.get_by_text("of run 59").count() == 0
        page.wait_for_timeout(2000)
        lines = (
            page.request.get(f"http://127.0.0.1:{port}/_stcore/metrics")
            .text()
            .splitlines()
        )
        accounted = next(
            int(line.split()[1])
            for line in lines
            if line.startswith("blitnoi_protocol_accounted_bytes ")
        )
        # One session's retained state, not sixty pages of it, and nothing
        # refused along the way.
        assert accounted < 32 * 1024 * 1024, accounted
        refusals = [
            line for line in lines if line.startswith("blitnoi_protocol_refusals_total")
        ]
        assert all(line.endswith(" 0") for line in refusals), refusals
        browser.close()


def test_one_session_s_flood_leaves_another_s_latency_within_budget(tmp_path):
    """An event flood from one client does not affect other sessions'
    latency budgets (R-12): while one page sends 100 clicks, another page's
    click still reaches its result within a few times its quiet latency."""
    script = tmp_path / "app.py"
    script.write_text(COUNTER, encoding="utf-8")
    port = free_port()
    with server(command(script, port), port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        quiet = browser.new_context().new_page()
        noisy = browser.new_context().new_page()
        for page in (quiet, noisy):
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("COUNT=0", exact=True)).to_be_visible(timeout=30000)
        quiet_button = quiet.get_by_role("button", name="Increment", exact=True)

        def latency(count):
            started = time.monotonic()
            quiet_button.click()
            expect(quiet.get_by_text(f"COUNT={count}", exact=True)).to_be_visible(
                timeout=15000
            )
            return time.monotonic() - started

        baseline = sorted(latency(n) for n in range(1, 6))[2]
        noisy_button = noisy.get_by_role("button", name="Increment", exact=True)
        for _ in range(100):
            noisy_button.dispatch_event("click")
        during = sorted(latency(n) for n in range(6, 11))[2]
        expect(noisy.get_by_text("COUNT=100", exact=True)).to_be_visible(timeout=60000)
        assert during < max(3 * baseline, baseline + 0.1), (baseline, during)
        browser.close()
