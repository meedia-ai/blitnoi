# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""One report for a campaign of several runs.

Reads `summary.md` in the campaign's directory, whose lines

    <!-- include ../<run>/report.md -->

stand for the reports of its runs (bench/report.py, or written by hand), and
writes into the directory:

- report.md: the summary with each run's report in place of its line, less
  its title, and its charts' paths made relative to the campaign;
- report.pdf: the same, with pandoc and XeLaTeX, A4 portrait.

    uv run --group bench python bench/campaign.py bench/reports/<campaign>
"""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from pathlib import Path

INCLUDE = re.compile(r"<!-- include (\S+) -->")
# What a run's report says of its own files, which the campaign's do not have.
OWN_FILES = "The charts also exist as PNG, and the whole report as `report.pdf`."
# A benchmark's timing, before the lines it printed (bench/report.py).
TIMING = re.compile(r"_[\d,.]+ s; other processes: .*_")

# Tables and printed lines small enough for a portrait page, but for the
# first page's; figures where the text puts them; each part on a new page,
# but for the first, under the title.
LATEX_HEADER = r"""
\usepackage{etoolbox}
\AtBeginEnvironment{longtable}{\ifnum\value{page}>1 \scriptsize\fi}
\AtBeginEnvironment{verbatim}{\scriptsize}
\usepackage{float}
\floatplacement{figure}{H}
\usepackage{titlesec}
\newcommand{\sectionbreak}{\ifnum\value{page}>1 \clearpage\fi}
\setcounter{tocdepth}{2}
\setkeys{Gin}{width=\linewidth,height=0.8\textheight,keepaspectratio}
"""


def _fence_output(lines: list[str]) -> list[str]:
    """The lines a benchmark printed, after its timing and until the next
    blank line, as a code block: as plain text they make one paragraph."""
    out: list[str] = []
    after_timing = printing = False
    for line in lines:
        if printing and not line.strip():
            out.append("```")
            printing = False
        elif after_timing and line.strip():
            out += ["", "```"]
            printing = True
        after_timing = TIMING.fullmatch(line) is not None
        out.append(line)
    if printing:
        out.append("```")
    return out


def included(campaign: Path, target: str) -> str:
    """A run's report, as part of the campaign's."""
    path = campaign / target
    lines = path.read_text(encoding="utf-8").splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    lines = [line for line in lines if line != OWN_FILES]
    base = path.parent.relative_to(campaign, walk_up=True).as_posix()
    text = "\n".join(_fence_output(lines))
    return re.sub(r"\]\((charts/[^)]+)\)", rf"]({base}/\1)", text).strip("\n")


def build(campaign: Path) -> None:
    """Writes report.md and report.pdf of the campaign in `campaign`."""
    summary = (campaign / "summary.md").read_text(encoding="utf-8")
    text = INCLUDE.sub(lambda m: included(campaign, m.group(1)), summary)
    (campaign / "report.md").write_text(text, encoding="utf-8")
    # XeLaTeX takes no SVG: the PNG that bench/report.py writes beside it.
    pdf = re.sub(r"(\]\([^)]+)\.svg\)", r"\1.png)", text)
    # The contents after the first part, which the summary opens with.
    parts = [m.start() for m in re.finditer(r"^# ", pdf, flags=re.MULTILINE)]
    if len(parts) > 1:
        contents = "```{=latex}\n\\clearpage\n\\tableofcontents\n```\n\n"
        pdf = pdf[: parts[1]] + contents + pdf[parts[1] :]
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "report.md"
        source.write_text(pdf, encoding="utf-8")
        header = Path(scratch) / "header.tex"
        header.write_text(LATEX_HEADER, encoding="utf-8")
        subprocess.run(
            [
                "pandoc",
                str(source),
                f"--resource-path={campaign}",
                "--pdf-engine=xelatex",
                f"--include-in-header={header}",
                "--variable=geometry:a4paper,margin=1.5cm",
                "--variable=mainfont:DejaVu Sans",
                "--variable=monofont:DejaVu Sans Mono",
                "--variable=fontsize:10pt",
                "--variable=colorlinks:true",
                "--output",
                str(campaign / "report.pdf"),
            ],
            check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("campaign", type=Path, help="the campaign's directory")
    args = parser.parse_args()
    build(args.campaign)
    print(f"Report written in {args.campaign}")


if __name__ == "__main__":
    main()
