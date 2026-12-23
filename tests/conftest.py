# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""What a failed run of the CI says without its log: GitHub turns these
lines into annotations of the job, which anybody may read, where the log
asks for an account with rights on the repository."""

import os

# GitHub shows ten annotations of a kind for a step.
SHOWN = 9
LINES = 15


def _data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _property(text: str) -> str:
    return _data(text).replace(":", "%3A").replace(",", "%2C")


def pytest_terminal_summary(terminalreporter):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    stats = terminalreporter.stats
    failed = [*stats.get("failed", []), *stats.get("error", [])]
    if not failed:
        return
    names = "\n".join(report.nodeid for report in failed)
    terminalreporter.write_line(
        f"::error title={len(failed)} failed or in error::{_data(names)}"
    )
    for report in failed[:SHOWN]:
        # The lines of the assertion or of the exception, the last ones of
        # what pytest prints.
        raised = [
            line for line in report.longreprtext.splitlines() if line.startswith("E ")
        ]
        text = "\n".join(raised[-LINES:]) or report.longreprtext[-2000:]
        terminalreporter.write_line(
            f"::error title={_property(report.nodeid)}::{_data(text)}"
        )
