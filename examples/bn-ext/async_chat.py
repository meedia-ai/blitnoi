# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An assistant whose answer streams while its sources are looked up, and which
a new prompt interrupts (Blitnoï extension, docs/specs/speci_issue_8488.md).

    uv run blitnoi run examples/bn-ext/async_chat.py

What top-level `await` gives this interface:

- `await bn.write_stream(...)` consumes an async generator — the token stream
  of an LLM SDK — and returns the whole answer, in one line;
- the stream reserves its place when it is called, so the sources, looked up
  at the same time, land in the placeholder above it and not wherever they
  happen to finish;
- a new prompt cancels the answer being streamed at its next await, without
  waiting for it to end, and the generator's `finally` keeps what had arrived
  on the client, which outlives the run;
- the sidebar button's callback is `async def`, awaited before the script body.

Replace `Model` with a real SDK and the page does not change:

    from anthropic import AsyncAnthropic

    @bn.cache_resource(scope="session")
    def model():
        return AsyncAnthropic()

    async with model().messages.stream(
        model=bn.secrets["anthropic_model"], max_tokens=512, messages=history
    ) as stream:
        answer = await bn.write_stream(stream.text_stream)

The client is cached for this session because it is bound to the loop this
session keeps; the global cache would hand it to a session whose loop differs
(docs/async-apps.md).
"""

import asyncio
import random

import blitnoi as bn

DOCUMENTS = [
    "runbook.md",
    "incidents-2026.csv",
    "sla.pdf",
    "stock-north.parquet",
    "returns-policy.md",
]


class Model:
    """Stands in for an async LLM client: it streams tokens, and it answers
    questions about the documents it finds."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.interrupted = ""  # what an answer had written when it was cut off
        self.answers = 0

    async def stream(self, prompt: str, seconds: float):
        self.answers += 1
        answer = (
            f"About *{prompt.strip()}*: everything is nominal, and the trend "
            "of the last six weeks holds."
        )
        words = answer.split()
        written = []
        try:
            for word in words:
                await asyncio.sleep(seconds)  # the model thinking, token by token
                written.append(word)
                yield word + " "
        finally:
            # Reached whether the answer ended, was cancelled by a newer run,
            # or had its generator closed. What is kept goes on the client:
            # a cancelled run must not count on writing to session state.
            self.interrupted = "" if len(written) == len(words) else " ".join(written)

    async def sources(self, prompt: str, seconds: float) -> list[str]:
        await asyncio.sleep(seconds)  # a vector store, a search API
        return sorted(random.Random(prompt).sample(DOCUMENTS, 3))


@bn.cache_resource(scope="session")
def model() -> Model:
    return Model()


async def clear() -> None:
    """An async callback: it is awaited to completion before the script body,
    so the page below is rendered with an empty history."""
    await asyncio.sleep(0.2)  # e.g. await model().conversations.delete(id)
    bn.session_state.messages = []
    model().interrupted = ""


async def show_sources(slot, prompt: str, seconds: float) -> list[str]:
    """A task of its own, writing into the placeholder it was given. It fills
    it as soon as the search returns, while the answer is still streaming."""
    slot.markdown(":gray[Looking for sources…]")
    found = await model().sources(prompt, seconds)
    slot.caption("Sources: " + ", ".join(found))
    return found


bn.title("💬 Async assistant")

with bn.sidebar:
    pace = bn.slider("Seconds per word", 0.0, 0.5, 0.15, 0.05, key="pace")
    lookup = bn.slider("Seconds to find the sources", 0.0, 3.0, 1.0, 0.5, key="lookup")
    bn.button("Clear the conversation", on_click=clear, width="stretch")
    bn.caption(
        "Slow the words down, ask something, then ask something else before "
        "the answer ends: the first one stops there and then."
    )

if "messages" not in bn.session_state:
    bn.session_state.messages = []

if model().interrupted:
    words = len(model().interrupted.split())
    bn.info(
        f"Your new prompt interrupted the previous answer after {words} "
        f"word{'s' if words > 1 else ''}: “{model().interrupted}…”",
        icon=":material/bolt:",
    )
    model().interrupted = ""

for role, content in bn.session_state.messages:
    with bn.chat_message(role):
        bn.markdown(content)

if prompt := bn.chat_input("Ask about the operations"):
    bn.session_state.messages.append(("user", prompt))
    with bn.chat_message("user"):
        bn.markdown(prompt)

    with bn.chat_message("assistant"):
        sources = bn.empty()  # reserved above the answer, filled from a task
        # In a running loop write_stream returns a Task, which starts the
        # stream in the place reserved here; the search runs alongside it.
        streaming = bn.write_stream(model().stream(prompt, pace))
        searching = asyncio.create_task(show_sources(sources, prompt, lookup))
        answer = await streaming
        await searching

    bn.session_state.messages.append(("assistant", answer))

bn.caption(
    f"Answers streamed on the loop this session keeps: {model().answers}. "
    f"Messages held: {len(bn.session_state.messages)}."
)
