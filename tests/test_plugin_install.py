"""#324: install a plugin from an uploaded .zip in Settings → Plugins."""

import asyncio
import io
import json
import stat
import textwrap
import zipfile

import pytest

import auth
import diagnostics
import http_handler
import persistence
import state
import users
from plugins import host as host_mod
from plugins import install as install_mod
from plugins import manifest as manifest_mod


def plugin_toml(plugin_id="example", name="Example", version="1.0.0", extra=""):
    return (
        f'id = "{plugin_id}"\nname = "{name}"\nversion = "{version}"\n'
        f'api_version = 1\nentry = "plugin.py"\n' + textwrap.dedent(extra)
    )


def make_zip(files, *, wrapper=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            path = f"{wrapper}/{name}" if wrapper else name
            if isinstance(content, zipfile.ZipInfo):
                zf.writestr(content, "")
            else:
                zf.writestr(path, content)
    return buf.getvalue()


def plugin_zip(plugin_id="example", version="1.0.0", entry=None, extra_manifest="",
               extra_files=None, wrapper=None, name="Example"):
    files = {
        "plugin.toml": plugin_toml(plugin_id, name, version, extra_manifest),
        "plugin.py": textwrap.dedent(entry).lstrip("\n") if entry else "def setup(core):\n    pass\n",
    }
    files.update(extra_files or {})
    return make_zip(files, wrapper=wrapper)


def multipart(data, filename="plugin.zip"):
    boundary = b"----spooler-test-boundary"
    head = (
        b"--" + boundary + b"\r\n"
        b'Content-Disposition: form-data; name="file"; filename="' + filename.encode() + b'"\r\n'
        b"Content-Type: application/zip\r\n\r\n"
    )
    body = head + data + b"\r\n--" + boundary + b"--\r\n"
    return body, f"multipart/form-data; boundary={boundary.decode()}"


def _call(method, path, cookie=None, body=None, raw=None, content_type=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = (
        method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1")
    if raw is None:
        raw = json.dumps(body).encode() if body is not None else b""
    hdrs = {"Content-Length": str(len(raw))}
    if content_type:
        hdrs["Content-Type"] = content_type
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("127.0.0.1", 1234)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    _, _, payload = out.partition(b"\r\n\r\n")
    status = int(out.split(b" ")[1]) if out else 0
    try:
        data = json.loads(payload)
    except Exception:
        data = None
    return status, data


class FakePrinter:
    def __init__(self, pid="p1", caps=()):
        self.id = pid
        self.name = f"Printer {pid}"
        self.capabilities = frozenset(caps)

    def to_dict(self):
        return {"id": self.id, "name": self.name, "state": "idle", "connected": True}


@pytest.fixture
def login(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_role("settings", ["view", "settings.manage"])
    users.create_user("cfg", "secret1", "settings")
    yield {"boss": auth._create_session("boss"), "cfg": auth._create_session("cfg")}
    auth._sessions.clear()


@pytest.fixture
def host(login, monkeypatch):
    root = persistence.DATA_DIR / "plugins"
    root.mkdir()
    h = host_mod.PluginHost(root, long_timeout=1, short_timeout=1)
    asyncio.run(h.load_all())
    monkeypatch.setattr(host_mod, "host", h)
    yield h


def _upload(cookie, data, filename="plugin.zip"):
    raw, ctype = multipart(data, filename)
    return _call("POST", "/api/plugins/install", cookie, raw=raw, content_type=ctype)


def _confirm(cookie, token):
    return _call("POST", f"/api/plugins/install/{token}", cookie)


def _discard(cookie, token):
    return _call("DELETE", f"/api/plugins/install/{token}", cookie)


# ── permission and upload switch ─────────────────────────────────────────────

def test_plugin_install_needs_plugins_install_and_can_be_switched_off(host, login, monkeypatch):
    data = plugin_zip()
    assert _upload(login["cfg"], data)[0] == 403
    assert _discard(login["cfg"], "nope")[0] == 403
    assert _call("DELETE", "/api/plugins/example", login["cfg"])[0] == 403

    monkeypatch.setenv("SPOOLER_PLUGIN_UPLOAD", "0")
    status, body = _upload(login["boss"], data)
    assert status == 403 and "disabled" in body["error"].lower()
    assert _confirm(login["boss"], "nope")[0] == 403
    assert _discard(login["boss"], "nope")[0] == 403


# ── the check/preview step ───────────────────────────────────────────────────

def test_uploading_a_zip_previews_it_without_writing_into_plugins(host, login):
    data = plugin_zip(extra_manifest="""
        [settings]
        schema = 1
        [[settings.fields]]
        key = "name"
        type = "string"
        label = "Name"
    """)
    status, preview = _upload(login["boss"], data)

    assert status == 200, preview
    assert preview["token"]
    assert preview["manifest"]["id"] == "example"
    assert preview["manifest"]["name"] == "Example"
    assert preview["manifest"]["version"] == "1.0.0"
    assert preview["upgrade_from"] is None and preview["downgrade"] is False
    assert "settings.manage" in preview["asks"]["permissions"]
    assert preview["asks"]["capabilities"] == []
    assert not (host.directory / "example").exists()
    assert list((host.directory / ".staging").iterdir())     # staged until confirmed

    status, result = _confirm(login["boss"], preview["token"])
    assert status == 200 and result["ok"] is True and result["state"] == "started"
    assert (host.directory / "example" / "plugin.toml").exists()
    assert host.plugins["example"].state == host_mod.STARTED
    records = [r for r in diagnostics.recent_records() if r["subsystem"] == "plugin"]
    assert any(r["code"] == "installed" and "example 1.0.0" in r["message"]
               and "boss" in r["message"] for r in records)
    # The token is one-use.
    assert _confirm(login["boss"], preview["token"])[0] == 404


def test_a_single_top_level_folder_in_the_zip_is_accepted(host, login):
    status, preview = _upload(login["boss"], plugin_zip(wrapper="Example-1.0.0"))
    assert status == 200, preview
    status, result = _confirm(login["boss"], preview["token"])
    assert status == 200 and result["state"] == "started"
    assert not (host.directory / "example" / "Example-1.0.0").exists()


def test_preview_shows_requirements_ui_permissions_and_missing_capability(host, login, monkeypatch):
    monkeypatch.setattr(state, "printers", {"p1": FakePrinter("p1"),
                                            "p2": FakePrinter("p2", ("printer.layer",))})
    extra = """
        requires = ["printer.layer"]
        [[ui]]
        slot = "nav.page"
        label = "Energy"
        icon = "zap"
        permission = "view"
        [[ui]]
        slot = "printer.card.actions"
        action = "power_off"
        label = "Power off"
        confirmation = "x"
        permission = "printer.control"
    """
    has_checks = hasattr(manifest_mod, "CheckSpec")
    if has_checks:
        extra += """
        [[check]]
        name = "print_start"
        permission = "print.start"
        """
    # `confirmation` is not a manifest key: use the valid `confirm` key.
    extra = extra.replace('confirmation = "x"', 'confirm = "Power off?"')
    status, preview = _upload(login["boss"], plugin_zip(extra_manifest=extra))
    assert status == 200, preview
    assert preview["asks"]["capabilities"] == ["printer.layer"]
    assert preview["asks"]["activation"]["unsupported"] == [
        {"printer_id": "p1", "missing": ["printer.layer"]}]
    assert preview["asks"]["activation"]["supported"] == ["p2"]
    assert {u["slot"] for u in preview["asks"]["ui"]} == {"nav.page", "printer.card.actions"}
    expected = {"view", "printer.control"} | ({"print.start"} if has_checks else set())
    assert expected <= set(preview["asks"]["permissions"])


@pytest.mark.parametrize("files,message", [
    ({"plugin.toml": plugin_toml(), "plugin.py": "x", "../../evil.py": "x"}, "path"),
    ({"plugin.toml": plugin_toml(), "plugin.py": "x", "/absolute.py": "x"}, "path"),
    ({"plugin.toml": plugin_toml(), "plugin.py": "x", "notes.exe": "x"}, "file type"),
    ({"plugin.py": "x"}, "plugin.toml"),
    ({"a/plugin.toml": plugin_toml(), "a/plugin.py": "x", "b/plugin.py": "x"}, "one top-level"),
    ({"plugin.toml": plugin_toml(), "plugin.py": "x", "a/plugin.toml": plugin_toml()},
     "plugin.toml"),
    ({"plugin.toml": plugin_toml(), "plugin.py": "import state\n"}, "core only"),
    ({"plugin.toml": plugin_toml(extra='requires = ["plugin:missing"]\n'),
      "plugin.py": "x"}, "not installed"),
])
def test_a_bad_zip_is_refused_at_the_check_step(host, login, files, message):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    status, data = _upload(login["boss"], buf.getvalue())
    assert status == 400 and message in data["error"].lower()
    assert not (host.directory / "example").exists()


def test_zip_slip_symlinks_and_special_files_are_refused(host, login):
    link = zipfile.ZipInfo("plugin.py")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    status, data = _upload(login["boss"], make_zip({"plugin.toml": plugin_toml(), "plugin.py": link}))
    assert status == 400 and ("link" in data["error"].lower() or "special" in data["error"].lower())

    fifo = zipfile.ZipInfo("helper.py")
    fifo.external_attr = (stat.S_IFIFO | 0o600) << 16
    status, data = _upload(login["boss"], make_zip({"plugin.toml": plugin_toml(),
                                                     "plugin.py": "x", "helper.py": fifo}))
    assert status == 400


def test_zip_limits_are_enforced(host, login, monkeypatch):
    monkeypatch.setattr(install_mod, "MAX_ZIP_BYTES", 200)
    status, data = _upload(login["boss"], plugin_zip())
    assert status == 413 and "large" in data["error"].lower()

    monkeypatch.setattr(install_mod, "MAX_ZIP_BYTES", 20 * 1024 * 1024)
    monkeypatch.setattr(install_mod, "MAX_UNPACKED_BYTES", 100)
    status, data = _upload(login["boss"], plugin_zip())
    assert status == 400 and "large" in data["error"].lower()


def test_staged_uploads_expire_and_can_be_discarded(host, login):
    raw, ctype = multipart(plugin_zip())
    status, preview = _call("POST", "/api/plugins/install", login["boss"], raw=raw,
                            content_type=ctype)
    token = preview["token"]
    assert (host.directory / ".staging" / token).exists()
    status, result = _discard(login["boss"], token)
    assert status == 200 and result["ok"] is True
    assert not (host.directory / ".staging" / token).exists()

    raw, ctype = multipart(plugin_zip())
    status, preview = _call("POST", "/api/plugins/install", login["boss"], raw=raw,
                            content_type=ctype)
    token = preview["token"]
    install_mod._staged[token] = install_mod._staged[token].__class__(
        **{**install_mod._staged[token].__dict__, "created": 0.0})
    assert _confirm(login["boss"], token)[0] == 404
    assert not (host.directory / ".staging" / token).exists()


# ── upgrades, rollback and removal ───────────────────────────────────────────

def test_reinstall_preview_flags_a_downgrade_and_a_reinstall(host, login):
    status, preview = _upload(login["boss"], plugin_zip(version="2.0.0"))
    assert status == 200
    assert _confirm(login["boss"], preview["token"])[0] == 200

    _, preview = _upload(login["boss"], plugin_zip(version="1.0.0"))
    assert preview["upgrade_from"] == "2.0.0" and preview["downgrade"] is True
    assert preview["reinstall"] is False
    _, preview = _upload(login["boss"], plugin_zip(version="1.0.0"))
    # the staged 1.0.0 is not installed yet; discarding it leaves 2.0.0
    _confirm(login["boss"], preview["token"])
    _, preview = _upload(login["boss"], plugin_zip(version="1.0.0"))
    assert preview["upgrade_from"] == "1.0.0" and preview["reinstall"] is True
    assert preview["downgrade"] is False


def test_upgrade_stops_the_old_copy_delivers_upgrade_and_keeps_data(host, login):
    extra_settings = """
        [settings]
        schema = 1
        [[settings.fields]]
        key = "note"
        type = "string"
        label = "Note"
    """
    v1_entry = """
        seen = []
        def setup(core):
            seen.append("install")
            core.on("lifecycle:stop", lambda p: seen.append("stop"))
            core.on("lifecycle:upgrade", lambda p: seen.append("upgrade"))
    """
    status, preview = _upload(login["boss"], plugin_zip(version="1.0.0", entry=v1_entry,
                                                       extra_manifest=extra_settings))
    assert status == 200, preview
    assert _confirm(login["boss"], preview["token"])[0] == 200
    old_module = host.plugins["example"].module
    host.plugins["example"].core.settings.set("note", "kept")

    v2_entry = """
        import asyncio
        seen = []
        async def slow(payload):
            seen.append("old-handler")
            await asyncio.sleep(60)
        def setup(core):
            seen.append(("start", core.settings.get("note")))
            core.on("lifecycle:upgrade", lambda p: seen.append(("upgrade", p["from"], p["version"])))
            core.on("event:print_started", lambda p: seen.append("new-event"))
    """
    status, preview = _upload(login["boss"], plugin_zip(version="1.1.0", entry=v2_entry,
                                                       extra_manifest=extra_settings))
    assert status == 200 and preview["upgrade_from"] == "1.0.0" and not preview["downgrade"]
    status, result = _confirm(login["boss"], preview["token"])
    assert status == 200 and result["ok"] is True and result["state"] == "started", result

    loaded = host.plugins["example"]
    assert loaded.manifest.version == "1.1.0" and loaded.state == host_mod.STARTED
    assert ("start", "kept") in loaded.module.seen
    assert ("upgrade", "1.0.0", "1.1.0") in loaded.module.seen
    assert "stop" in old_module.seen
    records = [r for r in diagnostics.recent_records() if r["subsystem"] == "plugin"]
    assert any(r["code"] == "upgraded" and "example 1.0.0 -> 1.1.0" in r["message"]
               and "boss" in r["message"] for r in records)
    asyncio.run(host.dispatch("event:print_started", {"printer_id": "p1"}))
    assert "new-event" in loaded.module.seen


def test_a_failed_upgrade_restores_the_old_plugin(host, login):
    v1_entry = """
        seen = []
        def setup(core):
            seen.append("v1")
    """
    status, preview = _upload(login["boss"], plugin_zip(version="1.0.0", entry=v1_entry))
    assert status == 200
    assert _confirm(login["boss"], preview["token"])[0] == 200
    old_toml = (host.directory / "example" / "plugin.toml").read_text()

    bad_v2 = "def setup(core):\n    raise RuntimeError('version 2 is broken')\n"
    status, preview = _upload(login["boss"], plugin_zip(version="2.0.0", entry=bad_v2))
    assert status == 200 and preview["upgrade_from"] == "1.0.0"
    status, result = _confirm(login["boss"], preview["token"])
    assert status == 400 and ("broken" in result["error"] or "start" in result["error"])
    assert (host.directory / "example" / "plugin.toml").read_text() == old_toml
    assert host.plugins["example"].manifest.version == "1.0.0"
    assert host.plugins["example"].state == host_mod.STARTED
    assert host.plugins["example"].module.seen == ["v1"]


def test_a_failed_fresh_install_leaves_no_plugin_behind(host, login):
    bad = "def setup(core):\n    raise RuntimeError('fresh broken')\n"
    status, preview = _upload(login["boss"], plugin_zip(entry=bad))
    assert status == 200
    status, result = _confirm(login["boss"], preview["token"])
    assert status == 400
    assert not (host.directory / "example").exists()
    assert "example" not in host.plugins


def test_confirm_refuses_if_a_dependency_disappeared(host, login):
    dep = plugin_zip("dep", entry="def setup(core):\n    pass\n")
    status, preview = _upload(login["boss"], dep)
    assert status == 200 and _confirm(login["boss"], preview["token"])[0] == 200

    needs = plugin_zip("needs", extra_manifest='requires = ["plugin:dep"]\n',
                       entry="def setup(core):\n    pass\n")
    status, preview = _upload(login["boss"], needs)
    assert status == 200
    asyncio.run(host.uninstall("dep", remove_files=True))
    status, data = _confirm(login["boss"], preview["token"])
    assert status == 400 and "not installed" in data["error"]
    assert "needs" not in host.plugins


def test_remove_removes_code_and_keeps_or_deletes_data(host, login):
    extra_settings = """
        [settings]
        schema = 1
        [[settings.fields]]
        key = "note"
        type = "string"
        label = "Note"
    """
    status, preview = _upload(login["boss"], plugin_zip(extra_manifest=extra_settings))
    assert status == 200 and _confirm(login["boss"], preview["token"])[0] == 200
    host.plugins["example"].core.settings.set("note", "kept")

    status, result = _call("DELETE", "/api/plugins/example", login["boss"])
    assert status == 200 and result["ok"] is True
    assert "example" not in host.plugins
    assert not (host.directory / "example").exists()
    data_dir = persistence.DATA_DIR / "plugin-data" / "example"
    assert data_dir.exists()
    records = [r for r in diagnostics.recent_records() if r["subsystem"] == "plugin"]
    assert any(r["code"] == "removed" and "example 1.0.0" in r["message"]
               and "boss" in r["message"] for r in records)

    status, preview = _upload(login["boss"], plugin_zip(extra_manifest=extra_settings))
    assert status == 200 and _confirm(login["boss"], preview["token"])[0] == 200
    status, result = _call("DELETE", "/api/plugins/example?data=1", login["boss"])
    assert status == 200 and result["ok"] is True
    assert not data_dir.exists()
    assert _call("DELETE", "/api/plugins/missing", login["boss"])[0] == 404


# ── refused folders, required plugins and the access switch (#334 review) ──

def _refuse_folder(host, name="broken"):
    folder = host.directory / name
    folder.mkdir()
    (folder / "plugin.toml").write_text('id = "broken"\nname = "Broken"\n')
    asyncio.run(host.load_all())
    assert any(item["directory"] == name for item in host.refused_plugins())


def test_a_valid_upload_replaces_a_refused_folder_of_the_same_id(host, login):
    _refuse_folder(host)
    status, preview = _upload(login["boss"], plugin_zip("broken", name="Fixed"))
    assert status == 200, preview
    assert preview["upgrade_from"] is None
    status, result = _confirm(login["boss"], preview["token"])
    assert status == 200 and result["state"] == "started"
    assert host.plugins["broken"].manifest.name == "Fixed"
    assert host.refused_plugins() == []


def test_a_refused_folder_can_be_removed_from_the_api_and_ui_list(host, login):
    _refuse_folder(host, "stuck")
    status, data = _call("DELETE", "/api/plugins/stuck", login["boss"])
    assert status == 200 and data["ok"] is True
    assert not (host.directory / "stuck").exists()
    assert host.refused_plugins() == []
    records = [r for r in diagnostics.recent_records() if r["subsystem"] == "plugin"]
    assert any(r["code"] == "removed" and "refused folder stuck" in r["message"]
               and "boss" in r["message"] for r in records)


def test_removing_a_plugin_another_installed_plugin_requires_is_refused(host, login):
    status, preview = _upload(login["boss"], plugin_zip("alpha"))
    assert status == 200 and _confirm(login["boss"], preview["token"])[0] == 200
    beta = plugin_zip("beta", extra_manifest='requires = ["plugin:alpha"]\n')
    status, preview = _upload(login["boss"], beta)
    assert status == 200 and _confirm(login["boss"], preview["token"])[0] == 200

    status, data = _call("DELETE", "/api/plugins/alpha", login["boss"])
    assert status == 400 and "beta requires plugin" in data["error"]
    assert "alpha" in host.plugins and (host.directory / "alpha").exists()

    assert _call("DELETE", "/api/plugins/beta", login["boss"])[0] == 200
    assert _call("DELETE", "/api/plugins/alpha", login["boss"])[0] == 200
    assert host.plugins == {}


def test_plugin_install_and_removal_need_login_and_the_list_reports_upload_enabled(
        host, login, monkeypatch):
    status, preview = _upload(login["boss"], plugin_zip())
    assert status == 200 and _confirm(login["boss"], preview["token"])[0] == 200
    status, data = _call("GET", "/api/plugins", login["boss"])
    assert status == 200 and data["upload_enabled"] is True

    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", False, raising=False)
    status, data = _upload(login["boss"], plugin_zip("other"))
    assert status == 403 and "login" in data["error"].lower()
    status, data = _call("DELETE", "/api/plugins/example", login["boss"])
    assert status == 403 and "login" in data["error"].lower()
    assert "example" in host.plugins
    status, data = _call("GET", "/api/plugins", login["boss"])
    assert status == 200 and data["upload_enabled"] is False


def test_macos_archive_junk_is_ignored(host, login):
    data = make_zip({
        "macjunk/plugin.toml": plugin_toml("macjunk", "Mac junk"),
        "macjunk/plugin.py": "def setup(core):\n    pass\n",
        "__MACOSX/macjunk/._plugin.toml": b"junk",
        "macjunk/.DS_Store": b"junk",
    })
    status, preview = _upload(login["boss"], data)
    assert status == 200, preview
    status, result = _confirm(login["boss"], preview["token"])
    assert status == 200 and result["state"] == "started"
    assert "macjunk" in host.plugins
