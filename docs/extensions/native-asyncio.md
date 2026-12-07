# Native asyncio

**Delivered, Tier 0.** Scripts and page files may use top-level `await`,
`async for` and `async with` on one persistent event loop per session.
Async callbacks run before the script body, in callback order. Async fragments
run concurrently and keep the containers reserved at their calls. Async dialogs,
pages and streams also work; in a running loop, await their returned Tasks:

```python
import blitnoi as bn


async def tokens():
    yield "Hello "
    yield "world"


text = await bn.write_stream(tokens())
```

A run finishes tracked async work, cancels remaining tasks, and wakes promptly
when a newer run interrupts a pending await. Use
`bn.cache_resource(scope="session")` for clients bound to the session loop.
As on Streamlit 1.67, plain scripts also have a current non-running loop;
loops the script creates itself retain their normal behavior.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.runner.nativeAsyncio` | `STREAMLIT_BLITNOI_RUNNER_NATIVE_ASYNCIO` | `true` |
| `blitnoi.runner.currentEventLoop` | `STREAMLIT_BLITNOI_RUNNER_CURRENT_EVENT_LOOP` | `false` |

`nativeAsyncio=false` disables the extensions. `currentEventLoop=true` opts
plain scripts into consuming async streams on their session loop, so a cached
client can stream across reruns. Both options have matching CLI flags and are
not scriptable. Streamlit ignores the `[blitnoi.runner]` table and reports its
options as invalid.

See [Async apps](../async-apps.md) for concurrency, cancellation, resource scope,
examples and the portable `asyncio.run(main())` form.
