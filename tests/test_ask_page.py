"""web/static/ask.html — the request page for people without a login.

It is one self-contained file on purpose: Settings → API access hands it out with the
server address and a key filled in, to be put on any other web server. So it is tested
as a file (the contract with that download, no HTML built from typed text) and through
the pure helpers it marks with `// <helpers>`, run under node.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parent.parent / "web" / "static" / "ask.html"
NODE = shutil.which("node")


def _page() -> str:
    return PAGE.read_text()


def _helpers() -> str:
    m = re.search(r"// <helpers>(.*?)// </helpers>", _page(), re.S)
    assert m, "the page marks its pure helpers with // <helpers> … // </helpers>"
    return m.group(1)


def _node(expr: str, tz: str = "UTC"):
    if not NODE:
        pytest.skip("node is not installed")
    script = f"{_helpers()}\nconsole.log(JSON.stringify({expr}));"
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20, env={"TZ": tz, "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# ── the file and the download from Settings ─────────────────────────────────

def test_the_page_is_a_self_contained_file():
    s = _page()
    assert "Ask for a print" in s
    assert not re.search(r'(src|href)="(?!#|https?://|\?)[^"]*\.(js|css)"', s), "no separate script or stylesheet"


def test_the_two_constants_settings_fills_in_are_there_exactly_once():
    """Settings → API access replaces these two lines in the page text; if they change the
    downloaded page silently has no address and no key."""
    s = _page()
    assert s.count('const SPOOLER_URL = "";') == 1 and s.count('const API_KEY = "";') == 1


def test_the_downloaded_page_is_still_valid_javascript():
    if not NODE:
        pytest.skip("node is not installed")
    s = _page().replace('const SPOOLER_URL = "";', 'const SPOOLER_URL = "https://spooler.example";') \
               .replace('const API_KEY = "";', 'const API_KEY = "sp_\\"quoted\\"";')
    script = "\n".join(re.findall(r"<script>(.*?)</script>", s, re.S))
    out = subprocess.run([NODE, "--check", "-"], input=script, capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr


def test_nothing_typed_by_people_is_put_into_the_page_as_html():
    """Titles, notes, names and replies come from outside. The page builds its elements and sets
    text; an innerHTML or insertAdjacentHTML would turn a title into markup."""
    s = _page()
    assert "innerHTML" not in s and "insertAdjacentHTML" not in s and "document.write" not in s
    assert "outerHTML" not in s


def test_it_asks_with_a_key_and_follows_without_one():
    s = _page()
    assert "/api/external/v1/requests" in s and "Bearer" in s
    assert "/api/public/requests/" in s


# ── the helpers ─────────────────────────────────────────────────────────────

def test_needed_by_is_the_end_of_that_day_here_not_where_the_server_is():
    assert _node('neededByEpoch("2030-05-01")', tz="UTC") == 1903910340
    assert _node('neededByEpoch("2030-05-01")', tz="Europe/Oslo") == 1903910340 - 2 * 3600   # CEST is UTC+2
    assert _node('neededByEpoch("")') is None


def test_the_request_body_drops_empty_fields_and_trims_the_rest():
    body = _node('requestBody({title: "  Hook  ", link: "", name: "Anna", email: " ", colour: "Black", '
                 'material: "", quantity: "2", needed_by: "", note: "  strong "})')
    assert body == {"title": "Hook", "name": "Anna", "colour": "Black", "quantity": "2", "note": "strong"}


def test_a_known_stage_has_a_step_and_a_text_and_declined_is_its_own_track():
    assert _node('STAGES.map(s => s[0])') == ["new", "approved", "queued", "printing", "done"]
    assert _node('stageIndex("printing")') == 3
    assert _node('stageIndex("declined")') == -1
    assert _node('stageText("queued")') == "In the print queue"
    assert _node('stageText("something-new")') == "something-new"      # a stage this page does not know is shown as sent


def test_a_link_is_only_a_link_when_it_is_http_or_https():
    assert _node('safeLink("https://example.com/m")') == "https://example.com/m"
    assert _node('safeLink("javascript:alert(1)")') == ""
    assert _node('safeLink("  http://example.com ")') == "http://example.com"
