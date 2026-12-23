# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Alerts every viewer sees at once, posted by the page or from outside it
(Blitnoï extension, docs/specs/speci_issue_10067.md).

    uv run blitnoi run examples/bn-ext/server_state_alerts.py

A value given a `ttl` is deleted when it expires, and the sessions that
follow it rerun then too. A value changed in place reruns nobody until
`notify` says so, and `bn.ext.request_rerun()` reruns every session, from
any thread, route or lifespan:

    # launcher.py, served by `blitnoi run launcher.py`
    import blitnoi as bn
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def publish(request):
        bn.ext.server_state.set("alert", (await request.json())["text"], ttl=120)
        return JSONResponse({"ok": True})

    app = bn.App(
        "examples/bn-ext/server_state_alerts.py",
        routes=[Route("/api/alert", publish, methods=["POST"])],
    )

Several replicas share the alerts through Redis, with
`[blitnoi.serverstate] backend = "redis"` in `.streamlit/config.toml`.
"""

import datetime

import blitnoi as bn

ALERT_SECONDS = 120
state = bn.ext.server_state


def now() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S")


bn.title("Control room")

alert = state.get("alert")  # this session follows "alert"
if alert:
    bn.error(alert, icon=":material/warning:")
else:
    bn.success("Nothing to report.", icon=":material/check_circle:")

text = bn.text_input("Alert", key="text", placeholder="Server room: 31 °C")
post, lift = bn.columns(2)
if post.button("Post it", type="primary", width="stretch"):
    # It goes on its own after ALERT_SECONDS, and the sessions showing it
    # rerun when it does.
    state.set("alert", text, ttl=ALERT_SECONDS)
    bn.rerun()
if lift.button("Lift it", width="stretch"):
    del state["alert"]
    bn.rerun()

bn.subheader("Log")
# The log is a list the sessions share. Appending changes the object in
# place, which reruns nobody: `notify` says that the key has moved on.
log = state.setdefault("log", [])
if bn.button("Note the hour"):
    with state.lock("log"):
        log.append(f"{now()} — noted")
        del log[:-5]
    state.notify("log")
    bn.rerun()
bn.code("\n".join(reversed(log)) or "empty", language=None)

if bn.button("Rerun every session"):
    # Not a change to a value: every session reruns, whatever it follows.
    bn.ext.request_rerun()
    bn.toast("Asked every session to rerun")

bn.caption(
    f"Keys held: {', '.join(sorted(state)) or 'none'}. An alert lasts "
    f"{ALERT_SECONDS} seconds. Posting the same text twice reruns nobody, "
    "since a value equal to the one held is not a change."
)
