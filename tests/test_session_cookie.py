"""The login session cookie must be persistent (Max-Age), not a browser-session
cookie, so an installed PWA or a mobile browser keeps the session across app
restarts instead of bouncing the user back to the login page."""

import auth
import http_handler


def _handler():
    h = object.__new__(http_handler.SPHandler)
    h.server = type("S", (), {})()  # no _is_https -> plain HTTP
    return h


def test_login_cookie_is_persistent_and_lax():
    cookie = _handler()._session_cookie("sometoken")
    assert f"Max-Age={auth.SESSION_TTL}" in cookie
    assert "SameSite=Lax" in cookie and "HttpOnly" in cookie


def test_logout_cookie_still_clears_immediately():
    cookie = _handler()._session_cookie("", clear=True)
    assert "Max-Age=0" in cookie


def test_secure_flag_added_over_https():
    h = _handler()
    h.server._is_https = True
    assert "; Secure" in h._session_cookie("sometoken")
