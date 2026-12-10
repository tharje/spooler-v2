"""public/index.html names its scripts and stylesheet without a version; Spooler
stamps ?v=<content hash> on each when it serves the page. A changed file gets a
new URL by itself, so nobody bumps a ?v=N by hand and two pull requests can't
collide on the same number."""

import hashlib
import io
import re
from pathlib import Path

import pytest

import asset_versions
import http_common
import http_handler

PUBLIC = Path(__file__).resolve().parent.parent / "public"


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def test_public_index_html_has_no_hand_written_versions():
    html = (PUBLIC / "index.html").read_text()
    assert not re.search(r'(?:src|href)="[\w.-]+\.(?:js|css)\?v=', html), \
        "Spooler stamps the versions; write app-x.js, not app-x.js?v=N"


def test_each_local_script_and_stylesheet_gets_its_content_hash(tmp_path):
    (tmp_path / "app-core.js").write_text('"use strict";\n')
    (tmp_path / "style.css").write_text("body{}\n")
    html = ('<link rel="stylesheet" href="style.css" />\n'
            '<script src="app-core.js"></script>\n')
    out = asset_versions.stamp(html, tmp_path)
    assert f'href="style.css?v={_hash(tmp_path / "style.css")}"' in out
    assert f'src="app-core.js?v={_hash(tmp_path / "app-core.js")}"' in out


def test_a_changed_file_gets_a_new_version(tmp_path):
    f = tmp_path / "app-core.js"
    f.write_text("one\n")
    first = asset_versions.stamp('<script src="app-core.js"></script>', tmp_path)
    f.write_text("two, and longer\n")
    second = asset_versions.stamp('<script src="app-core.js"></script>', tmp_path)
    assert first != second and _hash(f) in second


def test_remote_absolute_and_missing_files_are_left_alone(tmp_path):
    html = ('<script src="https://unpkg.com/x@1/x.min.js"></script>\n'
            '<script src="/config.js"></script>\n'
            '<script src="gone.js"></script>\n')
    assert asset_versions.stamp(html, tmp_path) == html


@pytest.fixture
def _bypass_auth(monkeypatch):
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)


@pytest.mark.parametrize("path, built", [("/", False), ("/old/", True)])
def test_the_served_index_html_carries_the_hashes(_bypass_auth, monkeypatch, tmp_path, path, built):
    """The current frontend's index.html: at / without a web/ build, at /old/ with one."""
    if built:
        (tmp_path / "index.html").write_text("<!doctype html><title>new</title>")
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", tmp_path)
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = "GET", path, "HTTP/1.1", f"GET {path} HTTP/1.1"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})({})
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    h.server = type("S", (), {})()
    h.do_GET()
    head, _, body = h.wfile.getvalue().partition(b"\r\n\r\n")
    html = body.decode()
    for name in ("app-core.js", "app-boot.js", "style.css"):
        assert f'{name}?v={_hash(PUBLIC / name)}"' in html, name
    assert f"Content-Length: {len(body)}" in head.decode()
