"""The plugin manifest and the signal registry (round one of #144)."""

import pytest

from plugins import manifest, signals


def _dir(tmp_path, entry=True):
    d = tmp_path / "plugins" / "example"
    d.mkdir(parents=True, exist_ok=True)
    if entry:
        (d / "plugin.py").write_text("def setup(core):\n    pass\n")
    return d


def _toml(**over):
    values = {
        "id": "example", "name": "Example", "version": "1.0.0", "api_version": 1,
        "entry": "plugin.py", "requires": ["printer.layer", "file.pauses_by_layer"],
    }
    values.update(over)
    lines = []
    for key, value in values.items():
        if key == "requires":
            lines.append("requires = [" + ", ".join(f'"{v}"' for v in value) + "]")
        elif isinstance(value, str):
            lines.append(f'{key} = "{value}"')
        else:
            lines.append(f"{key} = {value}")
    return ("\n".join(lines) + "\n").encode()


def test_a_manifest_is_read_with_its_requirements(tmp_path):
    d = _dir(tmp_path)
    m = manifest.parse(_toml(), d)
    assert (m.id, m.name, m.version, m.api_version, m.entry) == \
        ("example", "Example", "1.0.0", 1, "plugin.py")
    assert m.requires == ("printer.layer", "file.pauses_by_layer")
    assert m.capability_requires == ("printer.layer", "file.pauses_by_layer")
    assert m.plugin_requires == ()
    assert m.entry_path == d / "plugin.py"


def test_load_refuses_a_directory_without_a_manifest(tmp_path):
    d = tmp_path / "empty"
    d.mkdir()
    with pytest.raises(manifest.PluginError, match=r"no plugin\.toml"):
        manifest.load(d)


@pytest.mark.parametrize("missing", ["id", "name", "version", "api_version"])
def test_a_required_key_must_be_there(tmp_path, missing):
    values = {"id": "example", "name": "Example", "version": "1.0.0", "api_version": 1}
    del values[missing]
    body = "\n".join(f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}"
                     for k, v in values.items())
    with pytest.raises(manifest.PluginError, match=missing):
        manifest.parse(body.encode(), _dir(tmp_path))


def test_an_unknown_api_version_is_refused_by_name(tmp_path):
    with pytest.raises(manifest.PluginError, match=r"api_version 2.*supports 1"):
        manifest.parse(_toml(api_version=2), _dir(tmp_path))


def test_api_version_must_be_a_whole_number(tmp_path):
    with pytest.raises(manifest.PluginError, match="whole number"):
        manifest.parse(_toml(api_version="one"), _dir(tmp_path))


@pytest.mark.parametrize("bad", ["Example", "with space", "-leading", "trailing-", "a" * 41])
def test_the_id_has_a_shape(tmp_path, bad):
    with pytest.raises(manifest.PluginError, match="invalid plugin id"):
        manifest.parse(_toml(id=bad), _dir(tmp_path))


def test_a_round_two_block_says_so_instead_of_being_ignored(tmp_path):
    body = _toml() + b"\n[[settings]]\nkey = \"token\"\n"
    with pytest.raises(manifest.PluginError, match="round two"):
        manifest.parse(body, _dir(tmp_path))


def test_an_unknown_key_is_refused(tmp_path):
    with pytest.raises(manifest.PluginError, match="unknown key 'colour'"):
        manifest.parse(_toml(colour="red"), _dir(tmp_path))


def test_the_entry_must_stay_inside_the_plugin(tmp_path):
    with pytest.raises(manifest.PluginError, match="inside the plugin directory"):
        manifest.parse(_toml(entry="../other.py"), _dir(tmp_path))
    with pytest.raises(manifest.PluginError, match="inside the plugin directory"):
        manifest.parse(_toml(entry="/etc/passwd.py"), _dir(tmp_path))


def test_the_entry_must_exist_and_be_python(tmp_path):
    with pytest.raises(manifest.PluginError, match="does not exist"):
        manifest.parse(_toml(entry="missing.py"), _dir(tmp_path))
    with pytest.raises(manifest.PluginError, match=r"\.py"):
        manifest.parse(_toml(entry="plugin.txt"), _dir(tmp_path))


def test_an_unknown_capability_in_requires_is_refused(tmp_path):
    body = _toml(requires=["printer.teleport"])
    with pytest.raises(manifest.PluginError, match="not a known capability"):
        manifest.parse(body, _dir(tmp_path))


def test_a_plugin_requirement_names_another_plugin(tmp_path):
    body = _toml(requires=["plugin:base", "printer.layer"])
    m = manifest.parse(body, _dir(tmp_path))
    assert m.plugin_requires == ("base",) and m.capability_requires == ("printer.layer",)


def test_a_plugin_cannot_require_itself(tmp_path):
    with pytest.raises(manifest.PluginError, match="itself"):
        manifest.parse(_toml(requires=["plugin:example"]), _dir(tmp_path))


def test_requires_entries_must_be_qualified_and_unique(tmp_path):
    with pytest.raises(manifest.PluginError, match="printer/file capability"):
        manifest.parse(_toml(requires=["printer"]), _dir(tmp_path))
    with pytest.raises(manifest.PluginError, match="twice"):
        manifest.parse(_toml(requires=["printer.layer", "printer.layer"]), _dir(tmp_path))


def test_entry_defaults_to_plugin_py(tmp_path):
    body = b'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
    assert manifest.parse(body, _dir(tmp_path)).entry == "plugin.py"


# ── signals ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", sorted(f"lifecycle:{n}" for n in signals.LIFECYCLE))
def test_every_lifecycle_signal_is_accepted(name):
    assert signals.validate(name) == name


@pytest.mark.parametrize("name", sorted(f"event:{n}" for n in signals.EVENTS))
def test_every_event_is_accepted(name):
    assert signals.validate(name) == name


def test_an_action_belongs_to_the_plugin():
    assert signals.validate("action:snapshot") == "action:snapshot"
    assert signals.validate("action:test.connection") == "action:test.connection"


@pytest.mark.parametrize("name", ["event:status_update", "event:*", "lifecycle:booted",
                                  "action:Bad Name", "print_started", ""])
def test_unknown_or_unqualified_names_are_refused(name):
    with pytest.raises(signals.UnknownSignal):
        signals.validate(name)


def test_the_registry_does_not_carry_the_frame_stream():
    # `status_update` is a frame stream, not an occurrence: plugins follow state.
    assert "status_update" not in signals.EVENTS
