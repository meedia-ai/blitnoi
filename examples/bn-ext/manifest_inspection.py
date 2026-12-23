# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A site inspection checklist for the phone, installed on its home screen
under its own name and icon, and opening without the browser's bars (Blitnoï
extension, docs/specs/speci_issue_16157.md).

    uv run blitnoi run examples/bn-ext/manifest_inspection.py \\
        --blitnoi.manifest.name "Site inspection" \\
        --blitnoi.manifest.shortName "Inspect" \\
        --blitnoi.manifest.icon manifest_icon.png \\
        --blitnoi.manifest.themeColor "#0e1117"

Open it on a phone over HTTPS, or on the computer at http://localhost:8501,
and choose "Install app" or "Add to Home screen": the icon reads "Inspect",
and the app opens full screen, its status bar in the theme color. The icon's
path is relative to this script's folder.
"""

import datetime

import blitnoi as bn

bn.set_page_config(page_title="Site inspection", layout="centered")

name = bn.get_option("blitnoi.manifest.name")
if not name:
    bn.info(
        "Start the app with `--blitnoi.manifest.name` to make it installable: "
        "the command is at the top of this file.",
        icon=":material/install_mobile:",
    )

bn.title("Site inspection")
site = bn.selectbox("Site", ["Lyon depot", "Rotterdam terminal", "Hamburg yard"])
bn.date_input("Date", datetime.date(2026, 10, 1))

CHECKS = [
    "Fire exits clear",
    "Extinguishers in date",
    "Forklift log signed",
    "Spill kits stocked",
    "First-aid box complete",
]
done = [bn.checkbox(check, key=f"{site}-{check}") for check in CHECKS]
bn.progress(sum(done) / len(CHECKS), text=f"{sum(done)} of {len(CHECKS)} checks")
bn.camera_input("Photo of anything wrong")
bn.text_area("Notes")
if bn.button("Submit the inspection", type="primary", width="stretch"):
    bn.success(f"Inspection of {site} sent.")

if name:
    bn.caption(
        f"Installed as **{bn.get_option('blitnoi.manifest.shortName') or name}**, "
        f"opening {bn.get_option('blitnoi.manifest.display')}."
    )
