"""An install still on the old image (ghcr.io/tharje/spooler-v2) is told where Spooler lives now (#214).

The image does not move with the repository, so such an install would silently stop updating.
The Dockerfile records which image it was built as (SPOOLER_IMAGE); only an install that says it
is the old one is told. A build from source, or the new image, never is."""
from pathlib import Path

import project
import update_check

OLD = "ghcr.io/tharje/spooler-v2"
NEW = "ghcr.io/spooler-v2/spooler-v2"


def test_the_old_image_is_told_where_to_go():
    assert project.moved_notice(OLD, has_moved=True) == {"image": NEW}


def test_the_new_image_is_not():
    assert project.moved_notice(NEW, has_moved=True) is None


def test_a_build_from_source_is_not():
    assert project.moved_notice("", has_moved=True) is None
    assert project.moved_notice(None, has_moved=True) is None


def test_nobody_is_told_before_the_move_has_happened():
    assert project.moved_notice(OLD, has_moved=False) is None


def test_the_running_image_is_read_from_the_environment(monkeypatch):
    monkeypatch.setattr(project, "HAS_MOVED", True)
    monkeypatch.setenv("SPOOLER_IMAGE", OLD)
    assert project.moved_notice() == {"image": NEW}
    monkeypatch.delenv("SPOOLER_IMAGE")
    assert project.moved_notice() is None


def test_the_footer_gets_the_notice_next_to_the_update(monkeypatch):
    monkeypatch.setattr(project, "HAS_MOVED", True)
    monkeypatch.setenv("SPOOLER_IMAGE", OLD)
    monkeypatch.setattr(update_check, "status", lambda: None)
    notices = update_check.footer_notices()
    assert notices["update"] is None and notices["moved"] == {"image": NEW}


def test_the_notice_does_not_need_the_update_check_to_be_on(monkeypatch):
    """No network call is behind it: it only compares two names."""
    monkeypatch.setattr(project, "HAS_MOVED", True)
    monkeypatch.setenv("SPOOLER_IMAGE", OLD)
    monkeypatch.setattr(update_check, "is_enabled", lambda key: False)
    assert update_check.footer_notices()["moved"] == {"image": NEW}


def test_the_image_says_which_image_it_was_built_as():
    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text()
    assert "ARG SPOOLER_IMAGE=" in dockerfile and "ENV SPOOLER_IMAGE=$SPOOLER_IMAGE" in dockerfile
