"""A beta or dev image says so (#293).

beta.yml builds the image with SPOOLER_VERSION, for example 2.5.0+beta.1c564c2; a release
image (docker.yml) never sets it, so the tag and changelog.json stay the only release
version. The marker is build metadata, not a pre-release, so the update check does not tell
a beta tester that the release their beta was built after is "new".
"""

from pathlib import Path

import pytest

import backup
import logs
import persistence
import update_check as uc

ROOT = Path(__file__).parent.parent
MARKER = "2.5.0+beta.1c564c2"


@pytest.fixture
def changelog(tmp_path, monkeypatch):
    f = tmp_path / "changelog.json"
    f.write_text('[{"version": "2.5.0", "date": "2026-12-14", "changes": []}]')
    monkeypatch.setattr(persistence, "CHANGELOG_FILE", f)
    monkeypatch.delenv("SPOOLER_VERSION", raising=False)


def test_without_the_marker_the_version_is_the_changelogs(changelog):
    assert persistence.current_version() == "2.5.0"


def test_the_marker_wins_when_set(changelog, monkeypatch):
    monkeypatch.setenv("SPOOLER_VERSION", MARKER)
    assert persistence.current_version() == MARKER


@pytest.mark.parametrize("blank", ["", "   "])
def test_an_empty_marker_counts_as_unset(changelog, monkeypatch, blank):
    # The Dockerfile's ARG defaults to empty, so a release image has SPOOLER_VERSION="".
    monkeypatch.setenv("SPOOLER_VERSION", blank)
    assert persistence.current_version() == "2.5.0"


def test_a_beta_is_not_offered_the_release_it_was_built_after():
    assert uc.is_newer("2.5.0", MARKER) is False
    assert uc.is_newer("2.5.1", MARKER) is True


def test_the_footer_gets_the_running_version(changelog, monkeypatch):
    monkeypatch.setenv("SPOOLER_VERSION", MARKER)
    assert uc.footer_notices()["version"] == MARKER


def test_backups_read_the_marker_as_its_release_number():
    # A restore compares versions; "2.5.0+beta.x" must not parse as (0,), which would
    # accept a backup from any newer Spooler.
    assert backup._parse_version(MARKER) == (2, 5, 0)


def test_health_reports_the_marker(changelog, monkeypatch):
    import asyncio
    import httpx
    import transport
    monkeypatch.setenv("SPOOLER_VERSION", MARKER)
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            return await c.get("/api/health")
    r = asyncio.run(go())
    assert r.json()["version"] == MARKER


def test_the_dockerfile_takes_the_marker_as_a_build_arg():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "ARG SPOOLER_VERSION=" in dockerfile and "ENV SPOOLER_VERSION=$SPOOLER_VERSION" in dockerfile


def test_only_the_beta_workflow_sets_the_marker():
    workflows = ROOT / ".github" / "workflows"
    assert "SPOOLER_VERSION=" in (workflows / "beta.yml").read_text()
    assert "SPOOLER_VERSION" not in (workflows / "docker.yml").read_text()


@pytest.mark.parametrize("marker,channel", [
    ("2.5.0+beta.1c564c2", "beta"),
    ("2.5.0+dev.1a9d849", "dev"),
])
def test_the_marker_names_its_channel(monkeypatch, marker, channel):
    monkeypatch.setenv("SPOOLER_VERSION", marker)
    assert persistence.version_channel() == channel
    assert uc.footer_notices()["channel"] == channel


@pytest.mark.parametrize("marker", ["", "2.5.0", "2.5.0+other.abc", "2.5.0+dev"])
def test_a_release_or_non_channel_marker_has_no_channel(changelog, monkeypatch, marker):
    monkeypatch.setenv("SPOOLER_VERSION", marker)
    assert persistence.version_channel() is None
    assert uc.footer_notices()["channel"] is None


def test_startup_logs_the_version_and_an_unreleased_warning(monkeypatch, capsys):
    logs.log_startup("2.5.0+dev.1a9d849", "dev")
    out = capsys.readouterr().out
    assert "[Startup] Spooler 2.5.0+dev.1a9d849" in out
    assert "Unreleased dev build" in out and "not a release" in out


def test_startup_logs_a_release_without_the_unreleased_warning(capsys):
    logs.log_startup("2.5.0")
    out = capsys.readouterr().out
    assert "[Startup] Spooler 2.5.0" in out
    assert "Unreleased" not in out
