# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Blitnoï extension: snapshots of the page a viewer looks at, which any
static web server serves (docs/specs/speci_issue_611.md), and PDFs and
images of it (docs/specs/speci_issue_11832.md). `blitnoi export` and
`AppTest.export()` make them from a script, headlessly."""

from __future__ import annotations

import logging

from blitnoi import _blitnoi, _client_storage, _config
from blitnoi._state import current
from blitnoi.errors import StreamlitAPIException

__all__ = ["snapshot"]

_LOGGER = logging.getLogger(__name__)
OPTION = "blitnoi.export.inAppSnapshots"


def snapshot(  # noqa: PLR0913
    *,
    format: str = "zip",  # noqa: A002
    sidebar: bool = True,
    layout: str | None = None,
    max_rows: int | None = None,
    paper: str | None = None,
    landscape: bool | None = None,
    footer: bool | None = None,
    width: int | None = None,
    pixel_ratio: float | None = None,
    render_timeout: float | None = None,
) -> bytes:
    """Blitnoï extension: a snapshot of the calling session's page: the page
    as its viewer sees it, as the bytes of a zip file, which any static web
    server serves once unzipped, or of a single HTML file, which opens from
    disk; with no Python and no app server. Or the page as a PDF or a PNG,
    which a headless browser renders on the server.

    Pass the function itself as the data of `st.download_button`, which
    calls it when the viewer clicks, so that the file holds the values the
    viewer chose::

        st.download_button(
            "Download this report", data=bn.ext.export.snapshot,
            file_name="report.zip", mime="application/zip", on_click="ignore",
        )

    It can also be called from a widget's callback, which sees the page as
    it was before the interaction; not from the script's own code, while
    the page is not complete. It needs `blitnoi.export.inAppSnapshots = true`.
    A callback can keep the snapshot in a store with `bn.ext.storage`::

        def publish():
            bn.ext.storage.write("s3://reports/kpi.zip", bn.ext.export.snapshot())

        st.button("Publish", on_click=publish)

    A PDF or a PNG needs Playwright and a browser on the server
    (``pip install "blitnoi[pdf]" && playwright install chromium``)::

        st.download_button(
            "Download as PDF",
            data=functools.partial(bn.ext.export.snapshot, format="pdf"),
            file_name="report.pdf", mime="application/pdf", on_click="ignore",
        )

    Parameters
    ----------
    format : "zip", "html", "pdf", "png" or "xlsx"
        A zip file of the snapshot's folder, a single HTML file, a PDF, a
        PNG image of the whole page, or an Excel workbook of its tables
        (``pip install "blitnoi[xlsx]"``), one sheet per dataframe, data
        editor and table.
    sidebar : bool
        Whether the sidebar is in the snapshot.
    layout : "report" or "screen" or None
        PDF and PNG: "report" (the default) shows every tab, every expander
        open and every dataframe row, as static tables; "screen" shows the
        page as the viewer sees it.
    max_rows : int or None
        PDF and PNG, report layout: the rows shown of each dataframe, 10,000
        by default, 0 for all. A caption says where a table was cut.
    paper : str or None
        PDF: "a4" (the default), "letter", "legal", "a3", "a5" or
        "tabloid".
    landscape : bool or None
        PDF: landscape sheets.
    footer : bool or None
        PDF: whether each sheet has a footer with the page's title and its
        number, True by default.
    width : int or None
        PNG: the width at which the page is laid out, in CSS pixels, 1280 by
        default.
    pixel_ratio : float or None
        PNG: device pixels per CSS pixel, 2 by default.
    render_timeout : float or None
        PDF and PNG: seconds the browser may take, 60 by default, the wait
        for a free renderer included (``blitnoi.export.maxRenders``).
    """
    from blitnoi import _render  # noqa: PLC0415

    if format not in {"zip", "html", "xlsx", *_render.FORMATS}:
        raise StreamlitAPIException(
            f"`format` must be one of 'zip', 'html', 'pdf', 'png', 'xlsx', not {format!r}.",
            error_id="export-invalid-format",
        )
    options = _render.options(
        format,
        {
            "layout": layout,
            "max_rows": max_rows,
            "paper": paper,
            "landscape": landscape,
            "footer": footer,
            "width": width,
            "pixel_ratio": pixel_ratio,
            "render_timeout": render_timeout,
        },
    )
    if not _config.get_option(OPTION):
        raise StreamlitAPIException(
            "In-app snapshots are disabled. Set inAppSnapshots = true in the "
            "[blitnoi.export] table of .streamlit/config.toml to enable them.",
            error_id="export-snapshots-disabled",
        )
    # Imported here: a snapshot reads the page with protobuf, which only the
    # `testing` extra installs, and `blitnoi.ext` loads with every app.
    try:
        from blitnoi import _export  # noqa: PLC0415
        from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg  # noqa: PLC0415
    except ModuleNotFoundError as error:
        # ImportError.name, a string.
        # pylint: disable-next=no-member
        if error.name != "google" and not (error.name or "").startswith("google."):
            raise
        raise StreamlitAPIException(
            "bn.ext.export.snapshot() needs protobuf: install it with "
            '`pip install "blitnoi[testing]"` or `pip install protobuf`.',
            error_id="export-no-protobuf",
        ) from error
    context = current()
    if context is not None and not context.in_callback:
        raise StreamlitAPIException(
            "bn.ext.export.snapshot() cannot be called while the script runs: the "
            "page is not complete yet. Pass the function itself to "
            "st.download_button (data=bn.ext.export.snapshot), or call it from a "
            "callback.",
            error_id="export-snapshot-in-script-run",
        )
    if not _blitnoi.has_session():
        raise StreamlitAPIException(
            "bn.ext.export.snapshot() must be called from a running app.",
            error_id="export-no-session",
        )
    captured = _blitnoi.page_with_widgets_of_session()
    if captured is None or not captured[0]:
        raise StreamlitAPIException(
            "There is no page to export yet: the app has not completed a run.",
            error_id="export-no-page",
        )
    report = options is not None and options.layout == "report"
    encoded, widgets = captured
    page = _export.snapshot(
        [ForwardMsg.FromString(message) for message in encoded],
        script_path=None,
        sidebar=sidebar,
        report=report,
        max_rows=_export.max_rows_of(format, options),
        include_assets=format != "xlsx",
    )
    page.widgets = widgets
    for _ in range(page.replaced_components):
        _LOGGER.warning(_export.COMPONENT_WARNING)
    # The page the session keeps leaves out its runs' operations on browser
    # storage (docs/specs/speci_issue_5105.md, FR-12).
    if page.used_client_storage or _client_storage.used(_blitnoi.session_of_caller()):
        _LOGGER.warning(_export.CLIENT_STORAGE_WARNING)
    for rank, shown, total, _ in page.cuts:
        _LOGGER.info(
            "Dataframe %d of the page was cut to %d of %d rows (max_rows).",
            rank,
            shown,
            total,
        )
    # What the page loads from elsewhere, only when the deployment allows
    # the server to fetch it (docs/specs/speci_issue_11832.md, FR-10).
    remote = bool(_config.get_option("blitnoi.export.renderRemoteContent"))
    data = _export.to_bytes(page, format, options, remote=remote)
    for warning in page.workbook_warnings:
        _LOGGER.info(warning)
    return data
