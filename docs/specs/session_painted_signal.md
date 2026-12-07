# The previous element shows until a content fetched apart arrives

| | |
|---|---|
| Scope | The session protocol (`blitnoi.protocol.enabled`; *2026-11-24:* the only protocol, the option removed): elements with a content larger than `blitnoi.protocol.inlineBytes` |
| Status | **Signal added on 2026-10-14**: `<html data-blitnoi-pending>`, patch 0026 |
| Date | 2026-10-14 |
| Found by | A production app: on a loaded machine, after a click in the menu, the status widget was gone while the previous page stayed shown for seconds, and acceptance tests read the previous screen |

---

## 1. What happens

The session protocol sends a content larger than `inlineBytes` (16 KiB) by
reference: the browser fetches it over HTTP (`/_blitnoi/blob/…`), checks its
hash in a worker, and presents it in a task of its own (S-26). Until then,
`SessionRenderTree.decode` keeps the element or block the position showed
before, the previous run's included, so that a widget is not replaced by a
placeholder at each run.

The run's end is committed with the run's elements (patch 0015), so
`data-test-script-state` turns `notRunning` and the status widget hides
while such a position still shows the previous element. On an idle machine
the fetch takes a few milliseconds; on a loaded one, seconds.

Measured with a page that replaces a text by a 5,000-row dataframe at the
same position, the dataframe's Arrow buffer delayed 3 s: once the run
ended, the text of the previous run was still visible for those 3 s.

## 2. The signal

`SessionView` counts the contents of the page fetched apart and not shown
yet (those waiting and those being fetched; one that failed counts no more,
its position says the content is unavailable) and writes the count on
`<html data-blitnoi-pending>` after each change, the commit that shows a
content included. A test waits for `data-test-script-state="notRunning"` and
`data-blitnoi-pending="0"` (docs/session-protocol.md, Testing).

Outside the signal: the code of an element type shown for the first time
in the page loads lazily, and React shows nothing at its position for that
moment (90 ms in the measurement above); a test waits for that element.

## 3. Acceptance criteria

`tests/test_session_painted_signal_browser.py`: with the dataframe's
content delayed, once the run ended the attribute reads `1` and the
previous text is visible; once it reads `0`, the previous text is gone.
