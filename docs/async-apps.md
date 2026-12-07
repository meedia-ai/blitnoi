# Async apps

Blitnoï can run a script with `await`, `async for` or `async with` at top level:

```python
import asyncio
import blitnoi as bn

value = await asyncio.sleep(0.1, result="Ready")
bn.text(value)
```

An `await` expression on its own is not displayed by magic. Assign its value
and display it explicitly, or put the variable on the next line.

## The session loop

Each session owns a loop that survives reruns, including fragment runs and
source changes. It runs on the script thread. Different sessions have different
loops, so waiting or blocking in one session does not stall another session.
As in Streamlit 1.67, a plain script also has a current, non-running loop.
`asyncio.run()` still creates its own loop and clears the current loop when it
returns; the next run installs the session loop again. Do not close the session
loop yourself: a replacement cannot repair clients bound to the closed loop.

Use `bn.cache_resource(scope="session")` for a client tied to this loop.
A resource in the default global cache can be used by another session, whose
loop differs, or remain cached after its creator's loop has closed.

For HTTP requests, with `httpx` installed:

```python
import blitnoi as bn
import httpx


@bn.cache_resource(scope="session")
def client():
    return httpx.AsyncClient(base_url="https://example.com", timeout=10)


response = await client().get("/")
bn.text(response.status_code)
```

For an existing Motor application, with `motor` installed:

```python
import blitnoi as bn
from motor.motor_asyncio import AsyncIOMotorClient


@bn.cache_resource(scope="session")
def database():
    return AsyncIOMotorClient(bn.secrets["mongodb_uri"])


record = await database().app.records.find_one({"published": True})
bn.write(record)
```

For an async LLM SDK, with `anthropic` installed and its API key configured:

```python
import blitnoi as bn
from anthropic import AsyncAnthropic


@bn.cache_resource(scope="session")
def client():
    return AsyncAnthropic()


prompt = bn.chat_input("Message")
if prompt:
    async with client().messages.stream(
        model=bn.secrets["anthropic_model"],
        max_tokens=512,
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        answer = await bn.write_stream(stream.text_stream)
```

These examples cache clients across runs; applications own their explicit
client shutdown when evicting or replacing them. Cache lifecycle callbacks
remain synchronous, as in Streamlit 1.67. For a client needed for only one run,
prefer its `async with` interface so cancellation also closes it.

## Concurrent work and placement

An async fragment reserves its container immediately. Its body keeps that
container even when other fragments finish sooner:

```python
import asyncio
import blitnoi as bn


@bn.fragment
async def panel(name, delay):
    await asyncio.sleep(delay)
    bn.subheader(name)
    bn.text("Loaded")


left, middle, right = bn.columns(3)
with left:
    panel("Sales", 0.3)
with middle:
    panel("Stock", 0.1)
with right:
    panel("Returns", 0.2)
```

Even in this plain script, all three bodies run concurrently before the run
finishes. In an async script, each call returns an `asyncio.Task`; await it to
get the fragment's return value. In a plain script it returns a coroutine, so
existing `asyncio.run(fragment())` code retains Streamlit's behavior, including
its placement outside the fragment's empty container.

You can also reserve `bn.empty()` placeholders or containers and pass them to
ordinary tasks. Tasks have separate container stacks: `with column:` continues
to mean that column across awaits. Direct `bn.*` calls without a reserved
container share the page cursor, so their order follows execution order.
Widget keys still must be unique. Async fragments cannot use `parallel=True`.

An async dialog works the same way, returning a Task in a running loop and
completing synchronously in a plain script. An async page function or page file
runs with `await pg.run()` in an async entrypoint, or `pg.run()` in a plain one.
If a page Task is not awaited, Blitnoï finishes it before ending the run and logs
a warning once per page: subsequent script elements may precede it.

## Streams and callbacks

`await bn.write_stream(source)` accepts async generators and async iterables.
Its Task returns the complete string, or the list of chunks for mixed content.
The stream reserves its container at the call, even if it is awaited later.
Blitnoï also finishes streams the script does not await. Cancellation closes
iterators that provide `aclose()`.

Widget callbacks, dialog dismissal callbacks and component callbacks can
return coroutines. They run to completion before the script body, in the
normal callback order. Detection uses the returned value: lambdas, partials
and callable objects work too. Existing Tasks and Futures returned by a sync
callback are left alone. Async caching follows Streamlit 1.67: it caches the
awaited value and shares concurrent computations of the same key.

## Cancellation and blocking code

A newer run, timeout or session stop wakes the session loop and cancels its
work without waiting for another UI command. `bn.stop()`, `bn.rerun()` and
`bn.switch_page()` from a task affect the whole run. Use `try/finally` or async
context managers to release resources; propagate `asyncio.CancelledError`.
An external interrupt still stops code that catches cancellation at its next
UI command or session-state access.

A normal run first finishes its tracked fragments, dialogs, pages and streams,
including those they start, then cancels remaining user tasks. Cancellation
has a one-second grace period. A task that refuses cancellation causes its loop
to be retired with a warning, so it cannot resume in a later run. Session
teardown also closes async generators and the loop. There are no background
async tasks spanning reruns.

Blocking code inside a coroutine stalls that session's other tasks. Move
blocking I/O to `await asyncio.to_thread(...)`; it uses a bounded executor
shared by the sessions. Do not call `bn.*` from those worker threads. Asyncio
does not make CPU work faster; threads help CPU work only when it can run
without the GIL. Python cannot forcibly terminate a blocking worker function.

Inside an async script, `asyncio.run()` and `run_until_complete()` still raise
Python's nested-loop error. Use `await main()` instead. Blitnoï does not patch
asyncio or change loops that the script creates itself.

## Two examples to run

[`examples/bn-ext/async_dashboard.py`](../examples/bn-ext/async_dashboard.py)
fetches three services as concurrent async fragments, fills four metric
placeholders as their values arrive, and moves a blocking audit to
`asyncio.to_thread`, all in one run; each panel's button reruns that fragment
alone.
[`examples/bn-ext/async_chat.py`](../examples/bn-ext/async_chat.py) streams an
answer with `await bn.write_stream` while its sources are looked up beside it,
uses an async callback, and shows what a newer prompt interrupts. Both keep
their client in `bn.cache_resource(scope="session")`.

## Options and portability

```toml
[blitnoi.runner]
nativeAsyncio = true
currentEventLoop = false
```

`nativeAsyncio=false` disables these extensions: top-level await is again a
syntax error, and async callbacks are left unawaited. Streamlit 1.67's async
caching and current loop remain baseline behavior.

`currentEventLoop=true` opts plain scripts into consuming async streams on the
session loop. By default, each such stream uses a fresh loop, as on Streamlit.
The option fixes repeated streams from a loop-bound client, but changes which
loop the generator sees and when its background tasks are cancelled. It has
no effect when `nativeAsyncio=false`. It does not restore a current loop after
`asyncio.run()` or prevent a script from closing its loop.

Both options support `--blitnoi.runner.<option>` and the environment variables
`STREAMLIT_BLITNOI_RUNNER_NATIVE_ASYNCIO` and
`STREAMLIT_BLITNOI_RUNNER_CURRENT_EVENT_LOOP`. They are readable with
`bn.get_option`, but cannot be changed with `bn.set_option`. Streamlit ignores
the `[blitnoi.runner]` table and reports its options as invalid.

For one script that also runs on Streamlit, keep awaits inside an async function:

```python
import asyncio
import streamlit as st  # or: import blitnoi as st


async def main():
    value = await asyncio.sleep(0.1, result="Ready")
    st.text(value)


asyncio.run(main())
```

This portable form uses a new loop each time on both runtimes. It does not
provide Blitnoï's prompt interruption or preserve clients tied to that loop.
Top-level await requires a Blitnoï entrypoint; a conditional around an `await`
cannot make its syntax portable.

`blitnoi.testing.v1.AppTest` runs the same lifecycle as the server and accepts
an `async def` in `AppTest.from_function`. Its session finalizer closes the loop.
Plain AppTest runs use a temporary loop per run, as in Streamlit 1.67; native
asyncio keeps the session loop across runs.
