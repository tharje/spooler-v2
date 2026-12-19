"""spoolman.py — test_spoolman_connection() and the basic-auth header helper.

Network is always mocked here -- test_spoolman_connection() was separately
verified by hand against a real running Spoolman instance (confirmed the
real API: GET /api/v1/health -> {"status": "healthy"}), but these automated
tests must never make a real network call.
"""

import urllib.error
from unittest.mock import MagicMock, patch

import config
import spoolman


def test_auth_header_empty_when_no_user_configured():
    assert spoolman.spoolman_auth_header() == {}


# ── spoolman_ui_url(): what the browser's "Open Spoolman UI" button points at ──

def test_ui_url_is_proxied_path_by_default():
    config.set("spoolman.proxy", True)
    assert spoolman.spoolman_ui_url() == "/spoolman/"


def test_ui_url_is_internal_url_when_proxy_off_and_no_external():
    config.set("spoolman.url", "http://10.0.0.5:7912")
    config.set("spoolman.proxy", False)
    assert spoolman.spoolman_ui_url() == "http://10.0.0.5:7912/"


def test_ui_url_external_wins_when_set():
    config.set("spoolman.url", "http://10.0.0.5:7912")
    config.set("spoolman.proxy", False)
    config.set("spoolman.external_url", "https://spoolman.example.com")
    assert spoolman.spoolman_ui_url() == "https://spoolman.example.com/"


def test_ui_url_external_overrides_proxy_too():
    # an explicit external URL says "send the browser there directly",
    # proxy or not -- the server keeps talking to the internal URL regardless.
    config.set("spoolman.external_url", "https://spoolman.example.com")
    config.set("spoolman.proxy", True)
    assert spoolman.spoolman_ui_url() == "https://spoolman.example.com/"


def test_external_url_field_is_registered_with_env_fallback():
    field = config.FIELDS.get("spoolman.external_url")
    assert field is not None
    assert field.env == "SPOOLMAN_EXTERNAL_URL"
    assert field.schemes == ("http", "https")


def test_auth_header_set_when_user_configured():
    config.set("spoolman.auth_user", "admin")
    config.set("spoolman.auth_pass", "secret")
    headers = spoolman.spoolman_auth_header()
    assert headers["Authorization"].startswith("Basic ")


def test_spoolman_request_attaches_auth_header():
    config.set("spoolman.auth_user", "admin")
    config.set("spoolman.auth_pass", "secret")
    req = spoolman._spoolman_request("http://localhost:7912/api/v1/health")
    assert req.get_header("Authorization", "").startswith("Basic ")


def test_spoolman_request_sets_content_type_only_with_body():
    req_no_body = spoolman._spoolman_request("http://x/api")
    assert req_no_body.get_header("Content-type") is None
    req_with_body = spoolman._spoolman_request("http://x/api", method="POST", body=b"{}")
    assert req_with_body.get_header("Content-type") == "application/json"


@patch("spoolman.urllib.request.urlopen")
def test_test_connection_success(mock_urlopen):
    mock_urlopen.return_value.__enter__.return_value = MagicMock()
    result = spoolman.test_spoolman_connection()
    assert result["ok"] is True
    assert "ms" in result["message"]


@patch("spoolman.urllib.request.urlopen")
def test_test_connection_http_error(mock_urlopen):
    mock_urlopen.side_effect = urllib.error.HTTPError(
        "http://localhost:7912/api/v1/health", 401, "Unauthorized", {}, None
    )
    result = spoolman.test_spoolman_connection()
    assert result["ok"] is False
    assert "401" in result["message"]


@patch("spoolman.urllib.request.urlopen")
def test_test_connection_network_error(mock_urlopen):
    mock_urlopen.side_effect = TimeoutError("timed out")
    result = spoolman.test_spoolman_connection()
    assert result["ok"] is False
    assert "Could not reach" in result["message"]


# ── spoolman_use: distinguish failures before sending from unknown outcomes ──

def _use_error(exc):
    from unittest.mock import patch
    with patch("spoolman.urllib.request.urlopen", side_effect=exc):
        return spoolman.spoolman_use(12, 10.0)


def test_use_timeout_is_uncertain_not_retried():
    import urllib.error
    res = _use_error(urllib.error.URLError(TimeoutError("timed out")))
    assert res["outcome"] == "uncertain"
    assert "may or may not have been applied" in res["message"]


def test_use_connection_reset_is_uncertain_not_retried():
    import urllib.error
    res = _use_error(urllib.error.URLError(ConnectionResetError("reset by peer")))
    assert res["outcome"] == "uncertain"


def test_use_connection_refused_is_a_safe_error_to_retry():
    import urllib.error
    res = _use_error(urllib.error.URLError(ConnectionRefusedError("refused")))
    assert res["outcome"] == "error"
    assert "Could not reach Spoolman" in res["message"]


def test_use_dns_failure_is_a_safe_error_to_retry():
    import socket
    import urllib.error
    res = _use_error(urllib.error.URLError(socket.gaierror(-2, "no such host")))
    assert res["outcome"] == "error"
    assert "Could not reach Spoolman" in res["message"]


def test_use_direct_timeout_is_uncertain():
    res = _use_error(TimeoutError("timed out"))
    assert res["outcome"] == "uncertain"
