# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The benchmark of real apps (bench/bench_apps.py) and the page of its
results (bench/brief.py): the page a run leaves on each protocol, the ratio
of two frameworks, what is compared with what, the control, and the
corpus."""

import random
import socket
import sys
import tomllib
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))
common = pytest.importorskip("common")
bench_apps = pytest.importorskip("bench_apps")
brief = pytest.importorskip("brief")
protocol = pytest.importorskip("protocol")

from streamlit.proto.Element_pb2 import Element  # noqa: E402
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg  # noqa: E402

from blitnoi.proto import Session_pb2 as session  # noqa: E402


def _element(path, kind):
    message = ForwardMsg()
    message.metadata.delta_path.extend(path)
    getattr(message.delta.new_element, kind).SetInParent()
    return message


def _block(path):
    message = ForwardMsg()
    message.metadata.delta_path.extend(path)
    message.delta.add_block.SetInParent()
    return message


def test_a_page_keeps_the_last_element_at_each_place_without_placeholders():
    page = bench_apps.Page()
    page.apply(_element([0, 0], "skeleton"))
    page.apply(_element([0, 1], "empty"))
    page.apply(_element([0, 2], "markdown"))
    page.apply(_element([0, 0], "metric"))  # The content replaces its skeleton.
    assert page.signature() == {"markdown": 1, "metric": 1}
    assert len(page.shown()) == 3


def test_a_container_put_there_again_starts_empty():
    page = bench_apps.Page()
    page.apply(_block([0, 0]))
    page.apply(_element([0, 0, 0], "markdown"))
    page.apply(_element([0, 1], "button"))
    page.apply(_block([0, 0]))
    assert page.signature() == {"button": 1}


def _node(key, path, kind=None, *, whole=None):
    """A node of the session protocol: an element of `kind`, one sent whole
    by reference under the hash `whole`, or a block."""
    node = session.Node(key=key, path=path)
    if kind is not None:
        element = Element()
        getattr(element, kind).SetInParent()
        node.content.kind = session.Content.ELEMENT
        node.content.data = element.SerializeToString()
    elif whole is not None:
        node.content.kind = session.Content.ELEMENT
        node.content.payloads.add(hash=whole)
    else:
        node.content.kind = session.Content.BLOCK
    return node


def test_the_session_tree_follows_inserts_replacements_moves_and_removals():
    tree = bench_apps.Tree()
    for node in (
        _node(1, [0]),
        _node(2, [0, 0], "markdown"),
        _node(3, [0, 1], "button"),
        _node(4, [0, 2], "toast"),
    ):
        tree.apply(session.Operation(insert=node))
    assert tree.signature() == {"button": 1, "markdown": 1}
    tree.apply(session.Operation(replace=_node(2, [0, 0], "metric")))
    tree.apply(session.Operation(relocate=session.Relocate(key=3, path=[0, 5])))
    tree.apply(session.Operation(keep=session.Keep(keys=[2])))
    assert [e.WhichOneof("type") for e in tree.shown()] == ["metric", "toast", "button"]
    tree.apply(session.Operation(remove=session.Remove(keys=[3, 4, 99])))
    assert tree.signature() == {"metric": 1}


def test_an_element_sent_whole_counts_once_its_payload_is_fetched():
    whole: dict = {}
    tree = bench_apps.Tree(whole)
    tree.apply(session.Operation(insert=_node(1, [0], whole="abc")))
    assert tree.signature() == {}
    element = Element()
    element.dataframe.SetInParent()
    whole["abc"] = element
    assert tree.signature() == {"dataframe": 1}


def test_a_request_names_the_page_the_user_is_on():
    from streamlit.proto.BackMsg_pb2 import BackMsg

    message = BackMsg.FromString(protocol.rerun_request([], "abc"))
    assert message.rerun_script.page_script_hash == "abc"
    assert not BackMsg.FromString(protocol.RERUN).rerun_script.page_script_hash
    frame = session.ClientFrame.FromString(
        protocol.session_command(1, "client", 2, [], "abc")
    )
    assert frame.command.rerun.page_script_hash == "abc"
    assert frame.command.seq == 2


def _cacheable(path, kind, digest):
    message = _element(path, kind)
    message.hash = digest
    message.metadata.cacheable = True
    return message


def test_the_browser_cache_names_what_it_holds_and_resolves_references():
    cache = bench_apps.Cache()
    chart = _cacheable([0, 0], "vega_lite_chart", "abc")
    assert cache.resolve(chart) is chart
    assert cache.hashes() == ["abc"]
    request = protocol.BackMsg.FromString(protocol.rerun_request(cached=cache.hashes()))
    assert list(request.rerun_script.cached_message_hashes) == ["abc"]

    # The server refers to it, at another place of the page.
    reference = ForwardMsg(ref_hash="abc")
    reference.metadata.delta_path.extend([0, 3])
    resolved = cache.resolve(reference)
    assert resolved.delta.new_element.WhichOneof("type") == "vega_lite_chart"
    assert list(resolved.metadata.delta_path) == [0, 3]
    assert list(chart.metadata.delta_path) == [0, 0]


def test_the_browser_cache_forgets_what_no_run_used_for_a_while():
    cache = bench_apps.Cache()
    cache.resolve(_cacheable([0, 0], "markdown", "old"))
    for _ in range(cache.max_age):
        cache.finished()
    assert cache.hashes() == ["old"]
    cache.resolve(ForwardMsg(ref_hash="old"))  # Used again: it stays.
    for _ in range(cache.max_age):
        cache.finished()
    assert cache.hashes() == ["old"]
    cache.finished()
    assert cache.hashes() == []


def test_bytes_count_the_frames_as_the_wire_carries_them():
    assert bench_apps._frame(100, masked=False) == 102
    assert bench_apps._frame(100, masked=True) == 106
    assert bench_apps._frame(1000, masked=False) == 1004
    assert bench_apps._frame(70_000, masked=False) == 70_010


def test_a_ratio_comes_with_an_interval_that_holds_it():
    rng = random.Random(3)
    reference = [0.050 + rng.random() * 0.01 for _ in range(200)]
    ours = [value / 5 for value in reference]
    interval = bench_apps.ratio_interval(reference, ours, random.Random(1))
    assert interval["ratio"] == pytest.approx(5)
    assert interval["low"] <= interval["ratio"] <= interval["high"]
    assert bench_apps.ratio_interval([], [], random.Random(1)) == {}


NAMES = ("streamlit", "streamlit-nodelay", "blitnoi")


def _step(action_alike=True, exceptions=0, seconds=(0.04, 0.04, 0.01)):
    return {
        "action": "rerun",
        "same_action": action_alike,
        "same_page": True,
        "exceptions": dict.fromkeys(NAMES, exceptions),
        "seconds": dict(zip(NAMES, seconds, strict=True)),
        "down": dict(zip(NAMES, (4000, 4000, 500), strict=True)),
        "up": dict.fromkeys(NAMES, 100),
    }


def _frameworks():
    return [common.FRAMEWORKS[0], common.NODELAY, common.FRAMEWORKS[1]]


def test_steps_that_parted_or_showed_an_exception_are_left_out():
    done = {
        "open_seconds": dict.fromkeys(NAMES, 0.5),
        "open_bytes": dict.fromkeys(NAMES, 20_000),
        "cpu_seconds": dict(zip(NAMES, (0.4, 0.4, 0.1), strict=True)),
        "steps": [
            *[_step() for _ in range(8)],
            _step(action_alike=False),
            _step(exceptions=1, seconds=(0.001, 0.001, 0.001)),
        ],
    }
    memory = {
        "streamlit": {
            "loaded_bytes": 100e6,
            "per_session_bytes": 800e3,
            "per_session_stretches": [780e3, 810e3],
        },
        "blitnoi": {
            "loaded_bytes": 90e6,
            "per_session_bytes": 400e3,
            "per_session_stretches": [380e3, 410e3],
        },
    }
    summary = bench_apps.summarize([done], _frameworks(), memory)
    assert (summary["steps"], summary["compared"]) == (10, 8)
    against = summary["comparisons"]
    assert against["blitnoi vs streamlit"]["latency"]["ratio"] == pytest.approx(4)
    assert against["blitnoi vs streamlit-nodelay"]["cpu"] == pytest.approx(4)
    assert against["blitnoi vs streamlit"]["memory"] == pytest.approx(2)
    assert against["blitnoi vs streamlit"]["memory_apart"]
    assert against["blitnoi vs streamlit"]["bytes"] == pytest.approx(8)
    # The control has Streamlit's code: its memory is not measured.
    assert against["blitnoi vs streamlit-nodelay"]["memory"] is None
    assert "streamlit-nodelay vs streamlit" not in against
    # A slope that came out negative is no cost to compare.
    memory["blitnoi"] = {"loaded_bytes": 90e6, "per_session_bytes": -5e3}
    against = bench_apps.summarize([done], _frameworks(), memory)["comparisons"]
    assert against["blitnoi vs streamlit"]["memory"] is None
    assert not against["blitnoi vs streamlit"]["memory_apart"]


def test_a_session_costs_the_slope_of_the_crowd_and_overlaps_do_not_tell_apart():
    assert bench_apps._slope((83, 140e6), (323, 152e6)) == pytest.approx(50e3)
    assert bench_apps._slope((83, 140e6), (83, 152e6)) is None
    assert bench_apps._apart([50e3, 53e3], [101e3, 105e3])
    assert not bench_apps._apart([50e3, 99e3], [56e3, 57e3])
    assert not bench_apps._apart([50e3, None], None)


def test_blitnoi_is_compared_with_each_streamlit():
    assert bench_apps.pairs(list(NAMES)) == [
        ("blitnoi", "streamlit"),
        ("blitnoi", "streamlit-nodelay"),
    ]


def test_the_control_is_streamlit_with_one_more_directory_on_its_path():
    control = common.NODELAY
    assert control.package == "streamlit"
    path = dict(control.env)["PYTHONPATH"].split(":")[0]
    assert (Path(path) / "sitecustomize.py").is_file()

    class Args:
        control, only = True, None

    assert [f.name for f in common.frameworks_of(Args)] == list(NAMES)
    # Blitnoï speaks its session protocol, Streamlit and the control theirs.
    assert [f.protocol for f in common.frameworks_of(Args)] == [
        "streamlit",
        "streamlit",
        "session",
    ]


def test_the_control_turns_nodelay_on_where_asyncio_leaves_it_off():
    import asyncio
    import importlib.util
    from asyncio import base_events

    async def accepted_nodelay() -> int:
        got = asyncio.get_running_loop().create_future()

        def connected(_reader, writer):
            accepted = writer.get_extra_info("socket")
            got.set_result(accepted.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
            writer.close()

        # Bound as Streamlit binds its own: no protocol named.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = await asyncio.start_server(connected, sock=listener)
        _, writer = await asyncio.open_connection(*listener.getsockname())
        try:
            return await got
        finally:
            writer.close()
            server.close()

    original = base_events._set_nodelay
    try:
        assert asyncio.run(accepted_nodelay()) == 0
        spec = importlib.util.spec_from_file_location(
            "nodelay_control", BENCH / "controls" / "nodelay" / "sitecustomize.py"
        )
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        assert asyncio.run(accepted_nodelay()) == 1
    finally:
        base_events._set_nodelay = original


def test_over_a_network_blitnoi_compresses_as_for_a_far_browser():
    option = ("--server.enableWebsocketCompression", "true")
    streamlit, blitnoi = common.FRAMEWORKS
    assert bench_apps.as_for_a_far_browser(streamlit) is streamlit
    assert bench_apps.as_for_a_far_browser(common.NODELAY) is common.NODELAY
    far = bench_apps.as_for_a_far_browser(blitnoi)
    assert far.extra_options == (*blitnoi.extra_options, *option)
    assert (far.name, far.protocol) == ("blitnoi", "session")


def test_the_corpus_names_apps_at_a_commit():
    repos = tomllib.loads((BENCH / "corpus.toml").read_text(encoding="utf-8"))["repo"]
    assert {"demos", "gdp-dashboard-template"} <= {repo["name"] for repo in repos}
    for repo in repos:
        assert len(repo["commit"]) == 40
        assert repo["apps"]
        assert repo["license"]


def test_an_app_that_makes_its_dataset_grows_by_its_replacements():
    grow = {"rows": 100, "replace": [["size=100", "size={rows}"]]}
    script = "a = choice(x, size=100)\nb = choice(y, size=100)\n"
    assert bench_apps.grown(script, grow, 5000) == (
        "a = choice(x, size=5000)\nb = choice(y, size=5000)\n"
    )
    with pytest.raises(SystemExit, match="Nothing to replace"):
        bench_apps.grown("no such thing", grow, 5000)


def test_the_corpus_gives_an_app_at_each_size_asked_for(tmp_path, monkeypatch):
    manifest = tmp_path / "corpus.toml"
    manifest.write_text(
        """
[[repo]]
name = "tickets"
url = "https://github.com/streamlit/tickets"
commit = "0123456789abcdef"
license = "Apache-2.0"
apps = ["streamlit_app.py"]

[repo.grow]
rows = 100
replace = [["size=100", "size={rows}"]]

[[repo]]
name = "plain"
url = "https://github.com/streamlit/plain"
commit = "0123456789abcdef"
license = "Apache-2.0"
apps = ["streamlit_app.py"]
""",
        encoding="utf-8",
    )
    for name in ("tickets", "plain"):
        (tmp_path / "corpus" / name).mkdir(parents=True)
        (tmp_path / "corpus" / name / "streamlit_app.py").write_text(
            "n(size=100)\n", encoding="utf-8"
        )
    monkeypatch.setattr(bench_apps, "MANIFEST", manifest)
    monkeypatch.setattr(bench_apps, "CORPUS_DIR", tmp_path / "corpus")

    apps = bench_apps.corpus(None, [1000, 20000])
    assert [app.name for app in apps] == [
        "tickets",
        "tickets@1000",
        "tickets@20000",
        "plain",
    ]
    assert apps[2].script.read_text(encoding="utf-8") == "n(size=20000)\n"
    assert apps[2].script.parent == apps[0].script.parent
    assert apps[2].source.endswith("its 100 rows grown to 20,000")
    assert apps[0].script.read_text(encoding="utf-8") == "n(size=100)\n"
    with pytest.raises(SystemExit, match="none of these apps grows"):
        bench_apps.corpus(["plain"], [1000])


def test_the_page_names_an_app_with_its_rows():
    result = _result(0.01, 0.04)
    result["source"] = "https://github.com/streamlit/tickets at 0123456789ab"
    app = brief.App("tickets@20000", result)
    assert (app.title, app.origin) == ("tickets, 20,000 rows", "github.com/streamlit")


def _result(ours, theirs):
    def figures(seconds, received, per_session):
        return {
            "seconds": {"median": seconds},
            "cpu_seconds_per_step": seconds,
            "bytes_down_per_step": received,
            "open_bytes": 30_000,
            "memory_loaded_bytes": 120e6,
            "memory_per_session_bytes": per_session,
        }

    def against(reference, mine, received, memory):
        return {
            "latency": {
                "ratio": reference / mine,
                "low": reference / mine * 0.9,
                "high": reference / mine * 1.1,
            },
            "cpu": reference / mine,
            "bytes": received,
            "memory": memory,
        }

    return {
        "source": "https://github.com/streamlit/demos at e438289e23cb",
        "steps": 100,
        "compared": 98,
        "same_page": 98,
        "frameworks": {
            "streamlit": figures(theirs, 40_000, 800e3),
            "streamlit-nodelay": figures(theirs, 40_000, None),
            "blitnoi": figures(ours, 5_000, 400e3),
        },
        "comparisons": {
            "blitnoi vs streamlit": against(theirs, ours, 8.0, 2.0),
            "blitnoi vs streamlit-nodelay": against(theirs, ours, 8.0, None),
        },
    }


def _record():
    return {
        "environment": {
            "date": "2026-11-19T05:00:00+00:00",
            "python": "3.13.5",
            "platform": "Linux",
            "cpu": "A CPU",
            "cpus": 28,
            "streamlit": "1.67.0",
            "blitnoi": "0.22.0",
        },
        "apps": {
            "demos/bi-dashboard": _result(0.010, 0.040),
            "demos/agent-app": _result(0.500, 0.550),
        },
        "rounds": 3,
        "interactions": 50,
        "warmup": 5,
        "think_seconds": 0.3,
        "memory_sessions": 15,
        "memory_steps": 2,
        "server_cpus": [16, 17],
        "cpu_mhz": 2000,
    }


def test_the_page_of_a_run_gives_its_figures_and_its_limits():
    page = brief.page(_record(), "apps-test.json")
    assert "<title>Blitnoï real-apps benchmark</title>" in page
    # The geometric mean of ×4 and ×1.1, and the app that gains little.
    assert "×2.1" in page
    assert "<code>agent-app</code>: under ×1.5" in page
    assert "2 cores fixed at 2 GHz" in page
    assert page.index("bi-dashboard") < page.index("agent-app")
    assert brief.document(page).startswith("<!doctype html>")


def test_the_page_tells_what_an_open_session_costs_in_memory():
    page = brief.page(_record(), "apps-test.json")
    assert "An open session takes less memory by" in page
    assert "What an open session costs in memory" in page
    assert "a crowd of 48 sessions" in page


def test_the_page_calls_memory_the_same_when_the_measures_overlap():
    record = _record()
    for result in record["apps"].values():
        result["comparisons"]["blitnoi vs streamlit"]["memory_apart"] = False
    record["memory_crowd"] = 323
    page = brief.page(record, "apps-test.json")
    assert "a crowd of 323 sessions" in page
    assert "same<small>as Streamlit</small>" in page
    assert "more memory per session" not in page


def test_the_page_of_a_run_through_a_network_says_so():
    record = _record()
    assert "Everything runs on one machine" in brief.page(record, "apps-test.json")
    record["network"] = "50 ms, 20/5 Mbit/s"
    page = brief.page(record, "apps-test.json")
    assert "through a network of 50 ms, 20/5 Mbit/s" in page
    assert "Everything runs on one machine" not in page
    assert "those the network carried" in page


def test_a_run_without_memory_still_makes_a_page():
    record = _record()
    for result in record["apps"].values():
        for comparison in result["comparisons"].values():
            comparison["memory"] = None
        for figures in result["frameworks"].values():
            figures["memory_per_session_bytes"] = None
            figures["memory_loaded_bytes"] = None
    page = brief.page(record, "apps-test.json")
    assert "What an open session costs in memory" not in page
    assert "×2.1" in page


def test_a_run_of_when_blitnoi_had_two_protocols_still_makes_a_page():
    # Its results have a third framework, blitnoi-session, which the page
    # leaves out.
    record = _record()
    for result in record["apps"].values():
        result["frameworks"]["blitnoi-session"] = result["frameworks"]["blitnoi"]
        result["comparisons"]["blitnoi-session vs blitnoi"] = result["comparisons"][
            "blitnoi vs streamlit"
        ]
    page = brief.page(record, "apps-test.json")
    assert "×2.1" in page
    assert "Which of Blitnoï's two protocols" not in page
