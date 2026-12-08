"""The web demo (docs/demo/) is built from public/index.html by scripts/build_demo.py;
this fails as soon as index.html changes in a way the build no longer understands."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build_demo", ROOT / "scripts" / "build_demo.py")
build_demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_demo)


def test_index_html_still_builds_into_the_demo():
    html = build_demo.index_html((ROOT / "public" / "index.html").read_text())
    assert '<script src="demo-shim.js"></script>' in html
    assert "/config.js" not in html and "serviceWorker" not in html and 'rel="manifest"' not in html
    # the shim must come before the app, which takes over fetch and opens the socket
    assert html.index("demo-shim.js") < html.index("app-core.js")


def test_the_demo_versions_its_scripts_by_content():
    """The demo has no server to stamp ?v=, so the build does it."""
    import re
    html = build_demo.index_html((ROOT / "public" / "index.html").read_text())
    assert re.search(r'<script src="app-core\.js\?v=[0-9a-f]{10}"></script>', html)
    assert re.search(r'href="style\.css\?v=[0-9a-f]{10}"', html)
