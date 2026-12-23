# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Browser storage, `bn.ext.local_storage` and `bn.ext.cookies`
(docs/specs/speci_issue_5105.md): the session's view, the batches it sends,
what it makes of the browser's reports, and the errors of FR-11. The
browser's side runs in test_client_storage_browser.py."""

import datetime
import json

import pytest

import blitnoi as bn
from blitnoi import _client_storage
from blitnoi._context import _parse_cookies
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.util import patch_config_options


def run(script: str, **browser) -> AppTest:
    at = AppTest.from_string(script)
    at.local_storage.update(browser.get("local", {}))
    at.cookies.update(browser.get("cookies", {}))
    at.run()
    assert not at.exception, at.exception
    return at


def texts(at: AppTest) -> list[str]:
    return [element.value for element in at.text]


# Local storage.


def test_values_come_from_the_browser_and_writes_read_back_in_the_run():
    at = run(
        """
import blitnoi as bn
ls = bn.ext.local_storage
bn.text(repr(ls.get("theme")))
ls["theme"] = "dark"
ls["draft"] = {"title": "Hi", "tags": ["a"]}
bn.text(repr(ls["theme"]))
bn.text(repr(sorted(ls)))
bn.text(repr(ls.ready))
""",
        local={"theme": "light"},
    )
    assert texts(at) == ["'light'", "'dark'", "['draft', 'theme']", "True"]
    assert dict(at.local_storage) == {
        "theme": "dark",
        "draft": {"title": "Hi", "tags": ["a"]},
    }
    assert [(o["op"], o["key"]) for o in at.local_storage.operations] == [
        ("set", "theme"),
        ("set", "draft"),
    ]


def test_a_later_run_sees_what_an_earlier_one_wrote():
    at = AppTest.from_string(
        """
import blitnoi as bn
ls = bn.ext.local_storage
n = ls.get("n", 0)
bn.text(str(n))
ls["n"] = n + 1
"""
    )
    at.run()
    at.run()
    at.run()
    assert texts(at) == ["2"]
    assert at.local_storage == {"n": 3}


def test_delete_and_clear():
    at = run(
        """
import blitnoi as bn
ls = bn.ext.local_storage
del ls["a"]
ls.delete("missing")
bn.text(repr(dict(ls)))
try:
    del ls["missing"]
except KeyError:
    bn.text("KeyError")
ls.clear()
bn.text(repr(len(ls)))
""",
        local={"a": 1, "b": 2},
    )
    assert texts(at) == ["{'b': 2}", "KeyError", "0"]
    assert at.local_storage == {}
    assert [o["op"] for o in at.local_storage.operations] == ["del", "del", "clear"]


def test_an_expired_value_reads_as_absent(monkeypatch):
    at = AppTest.from_string(
        """
import datetime
import blitnoi as bn
ls = bn.ext.local_storage
if "short" not in ls and not bn.session_state.get("set"):
    bn.session_state.set = True
    ls.set("short", 1, expires_in=datetime.timedelta(seconds=1))
bn.text(repr(ls.get("short")))
"""
    )
    at.run()
    assert texts(at) == ["1"]
    (operation,) = at.local_storage.operations
    assert operation["expires"] is not None
    now = _client_storage._now_ms()
    monkeypatch.setattr(_client_storage, "_now_ms", lambda: now + 2000)
    at.run()
    assert texts(at) == ["None"]
    assert at.local_storage == {}


@pytest.mark.parametrize(
    ("statement", "error_id"),
    [
        ("bn.ext.local_storage['k'] = object()", "client-storage-unserializable"),
        ("bn.ext.local_storage['k'] = float('nan')", "client-storage-unserializable"),
        ("bn.ext.local_storage['k'] = 'x' * 2000", "client-storage-too-large"),
        ("bn.ext.local_storage[''] = 1", "client-storage-key-invalid"),
        (
            "bn.ext.local_storage.set('k', 1, expires_in=5)",
            "client-storage-expiry-invalid",
        ),
        ("bn.ext.cookies['a b'] = 'v'", "client-storage-cookie-name"),
        ("bn.ext.cookies['a=b'] = 'v'", "client-storage-cookie-name"),
        ("bn.ext.cookies['k'] = 'x' * 5000", "client-storage-cookie-too-large"),
        (
            "bn.ext.cookies.set('k', 'v', samesite='none', secure=False)",
            "client-storage-cookie-invalid",
        ),
        (
            "bn.ext.cookies.set('k', 'v', samesite='sometimes')",
            "client-storage-cookie-invalid",
        ),
        ("bn.ext.cookies.set('k', 1)", "client-storage-cookie-invalid"),
        (
            "bn.ext.cookies.set('k', 'v', path='/; Domain=evil')",
            "client-storage-cookie-invalid",
        ),
        ("bn.ext.cookies['_xsrf'] = 'v'", "client-storage-cookie-reserved"),
        ("bn.ext.cookies['_streamlit_xsrf'] = 'v'", "client-storage-cookie-reserved"),
        ("bn.ext.cookies['_streamlit_user'] = 'v'", "client-storage-cookie-reserved"),
        ("bn.ext.cookies.delete('blitnoi_session')", "client-storage-cookie-reserved"),
    ],
)
def test_invalid_use_raises_before_anything_is_sent(statement, error_id):
    # AC-8, AC-13.
    with patch_config_options({"blitnoi.clientstorage.maxValueBytes": 1024}):
        at = AppTest.from_string(
            f"""
import blitnoi as bn
try:
    {statement}
except bn.errors.StreamlitAPIException as error:
    bn.text(error.error_id)
"""
        )
        at.run()
    assert texts(at) == [error_id]
    assert at.local_storage.operations == []
    assert at.cookies.operations == []


def test_the_total_is_bounded_too():
    with patch_config_options({"blitnoi.clientstorage.maxTotalBytes": 100}):
        at = run(
            """
import blitnoi as bn
bn.ext.local_storage["a"] = "x" * 45
bn.ext.local_storage["a"] = "y" * 45
try:
    bn.ext.local_storage["b"] = "z" * 45
except bn.errors.StreamlitAPIException as error:
    bn.text(error.error_id)
"""
        )
    assert texts(at) == ["client-storage-too-large"]
    assert at.local_storage == {"a": "y" * 45}


def test_disabled_by_configuration():
    with patch_config_options({"blitnoi.clientstorage.enabled": False}):
        at = run(
            """
import blitnoi as bn
for use in (lambda: bn.ext.local_storage.get("a"), lambda: bn.ext.cookies.get("a")):
    try:
        use()
    except bn.errors.StreamlitAPIException as error:
        bn.text(error.error_id)
"""
        )
    assert texts(at) == ["client-storage-disabled"] * 2


def test_outside_a_session_it_refuses():
    for use in (
        lambda: bn.ext.local_storage.get("a"),
        lambda: bn.ext.cookies.set("a", "b"),
    ):
        with pytest.raises(StreamlitAPIException) as raised:
            use()
        assert raised.value.error_id == "client-storage-no-session"
    assert repr(bn.ext.local_storage) == "LocalStorage(<no session>)"


# Cookies.


def test_cookies_read_the_request_and_this_session_s_writes():
    at = run(
        """
import datetime
import blitnoi as bn
c = bn.ext.cookies
bn.text(repr(dict(c)))
c["theme"] = "dark"
c.set("token", "a b;c", httponly=True, max_age=datetime.timedelta(days=1))
del c["old"]
bn.text(repr(dict(c)))
""",
        cookies={"old": "1", "keep": "2"},
    )
    assert texts(at) == [
        "{'old': '1', 'keep': '2'}",
        "{'keep': '2', 'theme': 'dark', 'token': 'a b;c'}",
    ]
    assert at.cookies == {"keep": "2", "theme": "dark", "token": "a b;c"}
    headers = {o["key"]: o["header"] for o in at.cookies.operations}
    assert headers["theme"] == "theme=dark; Path=/; Secure; SameSite=Lax"
    assert headers["token"].startswith('token="a b\\073c"; Path=/; Max-Age=86400;')
    assert headers["token"].endswith("; Secure; HttpOnly; SameSite=Lax")
    assert headers["old"].startswith(
        'old=""; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970'
    )
    # A quoted value reads back as it was, as the server parses cookies.
    assert _parse_cookies(headers["token"].split(";")[0] + ";")["token"] == "a b;c"


def test_cookie_attributes_and_their_defaults():
    with patch_config_options(
        {
            "blitnoi.clientstorage.cookieSecure": False,
            "blitnoi.clientstorage.cookieSameSite": "strict",
        }
    ):
        at = run(
            """
import datetime
import blitnoi as bn
bn.ext.cookies.set(
    "a", "1", path="/app", domain="example.com",
    expires=datetime.datetime(2030, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
)
bn.ext.cookies.set("b", "2", max_age=0)
bn.text(repr("b" in bn.ext.cookies))
"""
        )
    headers = [o["header"] for o in at.cookies.operations]
    assert headers[0] == (
        "a=1; Path=/app; Domain=example.com; "
        "Expires=Wed, 02 Jan 2030 03:04:05 GMT; SameSite=Strict"
    )
    # Max-Age=0 removes the cookie, which the view shows at once.
    assert headers[1] == "b=2; Path=/; Max-Age=0; SameSite=Strict"
    assert texts(at) == ["False"]


def test_http_only_cookies_and_removals_go_through_the_server():
    at = AppTest.from_string(
        """
import blitnoi as bn
bn.ext.cookies["plain"] = "1"
bn.ext.cookies.set("secret", "2", httponly=True)
bn.ext.cookies.delete("gone")
"""
    )
    at.run()
    session_id = at._session.session_id
    stores = _client_storage._sessions[session_id]
    assert stores.sent == 1
    # The batch went to the server, for the session's next message.
    assert [o["header"].split(";")[0] for o in at.cookies.operations] == [
        "plain=1",
        "secret=2",
        'gone=""',
    ]


# The session's view, and the browser's reports.


def stores_with(local=None) -> _client_storage._Stores:
    stores = _client_storage._Stores()
    if local is not None:
        stores.receive({"seq": 0, "local": local})
    return stores


def set_op(stores, key, value):
    raw = _client_storage._encode(key, value, None)
    stores.queue_local(("set", key, raw), {"s": "l", "o": "set", "k": key, "v": raw})


def values(stores) -> dict:
    return _client_storage.decoded(stores.local_items())


def test_a_first_run_without_a_snapshot_asks_for_one_once():
    # AC-3: nothing to read, and the batch asks the browser for its keys.
    stores = stores_with()
    stores.snapshot_wanted = True
    assert values(stores) == {}
    set_op(stores, "a", 1)
    assert values(stores) == {"a": 1}
    batch = stores.batch("s", "p_")
    assert batch["snapshot"] is True
    assert batch["seq"] == 1
    assert stores.batch("s", "p_") is None


def test_a_snapshot_takes_the_writes_the_browser_had_not_applied():
    stores = stores_with({})
    set_op(stores, "a", 1)
    stores.batch("s", "p_")  # batch 1
    set_op(stores, "b", 2)
    stores.batch("s", "p_")  # batch 2
    # The browser applied batch 1 only when it took this snapshot.
    stores.receive({"seq": 1, "local": {"a": '{"v":1}', "x": '{"v":0}'}})
    assert values(stores) == {"a": 1, "b": 2, "x": 0}
    assert [batch for batch, _ in stores.local_ops.values()] == [2]


def test_a_failed_write_leaves_the_view():
    # AC-9: the browser's snapshot after a failure no longer has the value.
    stores = stores_with({})
    set_op(stores, "big", "x")
    stores.batch("s", "p_")
    stores.receive(
        {
            "seq": 1,
            "failed": [{"s": "l", "k": "big", "seq": 1, "reason": "quota"}],
            "local": {},
            "available": {"l": True, "c": True},
        }
    )
    assert values(stores) == {}
    assert stores.local_available


def test_a_refused_cookie_leaves_the_view_unless_written_again(caplog):
    stores = stores_with()
    stores.cookie_writes = {"a": (1, "1"), "b": (2, "2")}
    stores.receive(
        {
            "seq": 2,
            "failed": [
                {"s": "c", "k": "a", "seq": 1, "reason": "refused"},
                {"s": "c", "k": "b", "seq": 1, "reason": "refused"},
            ],
            "available": {"c": False},
        }
    )
    assert stores.cookie_writes == {"b": (2, "2")}
    assert not stores.cookies_available
    # One warning per reason, which names keys and never values.
    assert len(caplog.records) == 1
    assert "'a'" in caplog.text


def test_a_report_is_data():
    # FR-10: anything a browser sends that is not ours is dropped.
    stores = stores_with()
    stores.receive(
        {"seq": "1", "local": {"a": 1, "b": "not json", 3: "x"}, "failed": [1]}
    )
    assert stores.local == {"b": "not json"}
    assert values(stores) == {}


@pytest.mark.parametrize(
    "expiry", ["NaN", "Infinity", "-Infinity", "1e400", "true", '"tomorrow"']
)
def test_malformed_expiries_are_ignored(expiry):
    assert _client_storage._decode('{"v":1,"e":' + expiry + "}") is None


def test_deeply_nested_browser_data_is_ignored():
    depth = 10000
    assert (
        _client_storage._decode('{"v":' + "[" * depth + "0" + "]" * depth + "}") is None
    )


@pytest.mark.parametrize("initial", [None, {}])
def test_a_delayed_snapshot_preserves_more_than_a_thousand_writes(initial):
    stores = stores_with(initial)
    for i in range(1500):
        set_op(stores, str(i), i)
    stores.batch("s", "p_")
    stores.receive({"seq": 0, "local": {"browser": '{"v":true}'}})
    assert values(stores) == {"browser": True, **{str(i): i for i in range(1500)}}


def test_replay_compacts_repeated_writes_and_clear_without_losing_newer_values():
    stores = stores_with({"old": '{"v":0}'})
    for i in range(1500):
        set_op(stores, "same", i)
    stores.batch("s", "p_")
    assert len(stores.local_ops) == 1
    stores.queue_local(("clear",), {"s": "l", "o": "clear"})
    set_op(stores, "new", 1)
    stores.batch("s", "p_")
    set_op(stores, "new", 2)
    stores.receive({"seq": 1, "local": {"same": '{"v":1499}', "old": '{"v":0}'}})
    assert values(stores) == {"new": 2}
    stores.receive({"seq": 2, "local": {"new": '{"v":1}'}})
    assert values(stores) == {"new": 2}


def test_acknowledgements_release_replay_and_do_not_allow_stale_snapshots():
    stores = stores_with({})
    set_op(stores, "a", 1)
    stores.batch("s", "p_")
    set_op(stores, "b", 2)
    stores.receive({"seq": 1, "ack": True})
    assert list(stores.local_ops) == ["b"]
    stores.receive({"seq": 0, "local": {}})
    stores.receive({"seq": 200, "local": {}, "ack": True})
    assert values(stores) == {"a": 1, "b": 2}
    stores.batch("s", "p_")
    stores.receive({"seq": 2, "ack": True})
    assert not stores.local_ops


def test_byte_accounting_after_replacement_delete_clear_and_snapshot():
    stores = stores_with({"é": '{"v":"été"}'})
    set_op(stores, "é", "longer")
    set_op(stores, "b", "漢")
    stores.queue_local(("del", "é"), {"s": "l", "o": "del", "k": "é"})
    stores.batch("s", "p_")
    stores.receive({"seq": 0, "local": {"é": '{"v":0}', "x": '{"v":0}'}})
    assert stores.local_bytes == sum(
        len(k.encode()) + len(v.encode()) for k, v in stores.local_items().items()
    )
    stores.queue_local(("clear",), {"s": "l", "o": "clear"})
    assert stores.local_bytes == 0
    set_op(stores, "é", "漢")
    assert stores.local_bytes == len('é{"v":"漢"}'.encode())


def test_max_age_takes_precedence_over_expires():
    at = run("""
import datetime
import blitnoi as bn
bn.ext.cookies.set("live", "value", max_age=60,
    expires=datetime.datetime(2000, 1, 1, tzinfo=datetime.timezone.utc))
bn.text(bn.ext.cookies["live"])
""")
    assert texts(at) == ["value"]


def test_unrecognized_failure_reasons_do_not_grow_session_state():
    stores = stores_with()
    for i in range(100):
        stores.receive({"failed": [{"s": "c", "k": "k", "reason": str(i)}]})
    assert stores.warned == {"unknown"}


def test_a_cookie_failure_does_not_undo_a_later_write_in_the_same_batch():
    stores = stores_with()
    stores.cookie_writes["k"] = (1, "latest")
    stores.cookie_write_ids["k"] = 2
    stores.receive({"failed": [{"s": "c", "k": "k", "seq": 1, "i": 0}]})
    assert stores.cookie_writes["k"] == (1, "latest")
    stores.receive({"failed": [{"s": "c", "k": "k", "seq": 1, "i": 2}]})
    assert not stores.cookie_writes
    assert not stores.cookie_write_ids


def test_two_apps_have_their_own_prefix():
    # AC-5, FR-3.
    one = _client_storage.app_id("/srv/one/app.py", "")
    assert one == _client_storage.app_id("/elsewhere/app.py", "/")
    assert one != _client_storage.app_id("/srv/one/app.py", "two")
    assert one != _client_storage.app_id("/srv/one/other.py", "")
    with patch_config_options({"blitnoi.clientstorage.appId": "shared"}):
        assert _client_storage.prefix("/srv/app.py") == "blitnoi_ls_shared_"


def test_the_batch_is_json_the_frontend_reads():
    at = run(
        """
import blitnoi as bn
bn.ext.local_storage["k"] = {"é": [1, None]}
"""
    )
    (operation,) = at.local_storage.operations
    assert operation["value"] == {"é": [1, None]}
    raw = at._stored_local["k"]
    assert json.loads(raw) == {"v": {"é": [1, None]}}


def test_expires_in_is_kept_across_runs():
    at = AppTest.from_string(
        """
import datetime
import blitnoi as bn
if not bn.session_state.get("once"):
    bn.session_state.once = True
    bn.ext.local_storage.set("k", 1, expires_in=datetime.timedelta(days=1))
"""
    )
    at.run()
    stored = at._stored_local["k"]
    at.run()
    assert at._stored_local["k"] == stored
    assert json.loads(stored)["e"] > _client_storage._now_ms()


def test_date_formatting_is_in_utc():
    local = datetime.datetime(
        2030, 6, 1, 12, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=2))
    )
    assert _client_storage._http_date(local) == "Sat, 01 Jun 2030 10:00:00 GMT"


def test_an_exported_page_writes_nothing_in_the_browser():
    # AC-12: the operations a run's messages carry stay out of a snapshot,
    # which says so.
    from blitnoi import _export
    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

    finished = ForwardMsg()
    finished.script_finished = ForwardMsg.FINISHED_SUCCESSFULLY
    batch = b'[{"seq":1,"ops":[]}]'
    carried = ForwardMsg.FromString(
        finished.SerializeToString() + b"\xda\x3e" + bytes([len(batch)]) + batch
    )
    page = _export.snapshot([carried], script_path="app.py")
    assert page.used_client_storage
    assert b'"seq"' not in page.protos
    assert not _export.snapshot([finished], script_path="app.py").used_client_storage


def test_the_run_a_failure_brings_reruns_nothing_more(monkeypatch):
    # FR-6: a run that writes what the browser refuses reruns once, not
    # forever: its batch is quiet, and the browser reports without a rerun.
    from blitnoi import _blitnoi

    batches = []
    send = _blitnoi.client_storage_send
    monkeypatch.setattr(
        _client_storage._blitnoi,
        "client_storage_send",
        lambda session_id, batch, count: (
            batches.append(json.loads(batch)),
            send(session_id, batch, count),
        ),
    )
    at = AppTest.from_string(
        """
import blitnoi as bn
bn.ext.local_storage["visits"] = bn.ext.local_storage.get("visits", 0) + 1
"""
    )
    at.run()
    assert "quiet" not in batches[-1]
    _blitnoi.client_storage_report(
        at._session.session_id,
        json.dumps(
            {
                "seq": 1,
                "failed": [{"s": "l", "k": "visits", "seq": 1, "reason": "quota"}],
                "local": {},
                "rerun": True,
            }
        ),
    )
    at.run()
    assert batches[-1]["quiet"] is True
    at.run()
    assert "quiet" not in batches[-1]
