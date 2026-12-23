# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The page's language, `<html lang>` (docs/specs/speci_issue_1353.md, FR-18,
AC-9): with `blitnoi.i18n.setHtmlLang`, the page Blitnoï serves declares the
locale of each request, and nothing else changes; without it, the page is
the bundle's, byte for byte, once what Blitnoï always adds at the start of
its head (test_margins_served.RELOAD) is taken out. And its direction
(docs/specs/speci_issue_552.md, §8): with `blitnoi.i18n.setHtmlDir` too, a
right-to-left locale's page declares `dir="rtl"`."""

import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from test_margins_served import FRONTEND_INDEX, RELOAD

STOCK = FRONTEND_INDEX.read_bytes()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def serve(folder: Path, *flags: str, stderr=subprocess.DEVNULL):
    port = free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "blitnoi",
            "run",
            str(folder / "app.py"),
            "--server.headless",
            "true",
            "--server.port",
            str(port),
            *flags,
        ],
        stdout=subprocess.DEVNULL,
        stderr=stderr,
    )
    deadline = time.monotonic() + 30
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
        except OSError:
            if process.poll() is not None:
                return process, port
            if time.monotonic() > deadline:
                process.terminate()
                raise
            time.sleep(0.1)
        else:
            return process, port


def page(port: int, *, accept: str | None = None, query: str = "") -> bytes:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/{query}")
    if accept:
        request.add_header("Accept-Language", accept)
    body = urllib.request.urlopen(request).read()
    # The reload script, once, at the start of the head; the rest is compared.
    assert len(RELOAD.findall(body)) == 1, "the reload script is in the page"
    return RELOAD.sub(b"", body, count=1)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    folder = tmp_path_factory.mktemp("lang")
    (folder / "app.py").write_text(
        "import blitnoi as bn\nbn.write('hello')\n", encoding="utf-8"
    )
    for locale in ("ja", "fr", "ar"):
        messages = folder / "locales" / locale / "LC_MESSAGES"
        messages.mkdir(parents=True)
        (messages / "messages.po").write_text(
            'msgid "hello"\nmsgstr "x"\n', encoding="utf-8"
        )
    return folder


@pytest.fixture(scope="module")
def declared(app):
    process, port = serve(
        app, "--blitnoi.i18n.setHtmlLang", "true", "--blitnoi.i18n.queryParam", "lang"
    )
    yield port
    process.terminate()
    process.wait(timeout=10)


@pytest.mark.parametrize(
    ("accept", "query", "lang"),
    [
        ("ja", "", "ja"),
        ("fr-CA,fr;q=0.9", "", "fr-CA"),
        ("de, ja;q=0.5, fr;q=0.8", "", "fr"),
        ("fr", "?lang=ja", "ja"),
        ("fr", "?lang=zz", "fr"),
    ],
)
def test_the_page_declares_the_request_s_locale(declared, accept, query, lang):
    body = page(declared, accept=accept, query=query)

    assert f'<html lang="{lang}">'.encode() in body
    # The attribute is all that changes: no script is added.
    assert body.replace(f'<html lang="{lang}">'.encode(), b'<html lang="en">') == STOCK


def test_a_page_in_the_default_locale_is_the_bundle_s(declared):
    assert page(declared, accept="de") == STOCK
    assert page(declared) == STOCK


def test_without_the_option_the_page_is_the_bundle_s(app):
    process, port = serve(app)
    try:
        assert page(port, accept="ja") == STOCK
        assert page(port, accept="ja", query="?lang=ja") == STOCK
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture(scope="module")
def directed(app):
    process, port = serve(
        app,
        "--blitnoi.i18n.setHtmlLang",
        "true",
        "--blitnoi.i18n.setHtmlDir",
        "true",
        "--blitnoi.i18n.queryParam",
        "lang",
    )
    yield port
    process.terminate()
    process.wait(timeout=10)


@pytest.mark.parametrize(
    ("accept", "query", "html"),
    [
        ("ar", "", '<html lang="ar" dir="rtl">'),
        ("ar-EG,ar;q=0.9", "", '<html lang="ar-EG" dir="rtl">'),
        ("fr", "?lang=ar", '<html lang="ar" dir="rtl">'),
        ("fr", "", '<html lang="fr">'),
        ("ja", "", '<html lang="ja">'),
    ],
)
def test_a_right_to_left_locale_s_page_declares_its_direction(
    directed, accept, query, html
):
    body = page(directed, accept=accept, query=query)

    assert html.encode() in body
    # The attributes are all that changes.
    assert body.replace(html.encode(), b'<html lang="en">') == STOCK


def test_the_default_locale_s_page_stays_the_bundle_s_with_the_direction(directed):
    assert page(directed) == STOCK
    assert page(directed, accept="de") == STOCK


def test_without_set_html_dir_the_page_has_no_direction(declared):
    body = page(declared, accept="ar")

    assert b'<html lang="ar">' in body
    assert b"dir=" not in body


def test_set_html_dir_alone_stops_the_server(app):
    process, port = serve(
        app, "--blitnoi.i18n.setHtmlDir", "true", stderr=subprocess.PIPE
    )
    try:
        assert process.wait(timeout=30) != 0
        message = process.stderr.read().decode()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
    assert "blitnoi.i18n.setHtmlDir" in message
    assert "blitnoi.i18n.setHtmlLang" in message
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health")
