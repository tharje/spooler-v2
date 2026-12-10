"""The web demo (docs/demo/) is web/ built for /spooler-v2/demo by scripts/build_demo.py,
with demo-shim.js standing in for the server. This fails as soon as a page of the build
changes in a way the demo build no longer understands."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("build_demo", ROOT / "scripts" / "build_demo.py")
build_demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_demo)

# A page as SvelteKit's static adapter writes it (web/src/app.html, built for the demo's base).
PAGE = """<!doctype html>
<html lang="en" class="dark">
	<head>
		<meta charset="utf-8" />
		<link rel="icon" href="/spooler-v2/demo/icon.svg" type="image/svg+xml" />
		<link rel="manifest" href="/spooler-v2/demo/manifest.json" />
		<meta name="theme-color" content="#0d0e12" />
		<link href="/spooler-v2/demo/_app/immutable/entry/start.abc.js" rel="modulepreload">
	</head>
	<body data-sveltekit-preload-data="hover">
		<div style="display: contents">
			<script>
				{ __sveltekit_x = { base: "/spooler-v2/demo" };
				  Promise.all([import("/spooler-v2/demo/_app/immutable/entry/start.abc.js")]).then(([kit]) => kit.start()); }
			</script>
		</div>
	</body>
</html>
"""


def test_a_page_gets_the_shim_before_the_app_starts():
    html = build_demo.page_html(PAGE)
    data, shim = html.index('src="/spooler-v2/demo/demo-data.js"'), html.index('src="/spooler-v2/demo/demo-shim.js"')
    assert data < shim < html.index("modulepreload") < html.index("kit.start")
    assert 'href="/spooler-v2/demo/demo.css"' in html
    assert '<meta name="robots" content="noindex">' in html


def test_a_page_is_not_an_installable_app_here():
    """No server, no service worker and no push: the manifest goes."""
    assert 'rel="manifest"' not in build_demo.page_html(PAGE)


def test_a_page_the_build_no_longer_matches_stops_the_build():
    with pytest.raises(SystemExit):
        build_demo.page_html("<html><body>no head</body></html>")


def test_the_demo_is_built_for_its_address_on_github_pages():
    assert build_demo.BASE == "/spooler-v2/demo"


def test_the_request_page_is_not_part_of_the_demo():
    """It asks a Spooler server for prints; the demo has none, so the page would only fail."""
    assert {"ask.html", "sw.js", "manifest.json"} <= build_demo.LEAVE_OUT
