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


def test_a_settings_manifest_is_parsed_with_groups_fields_and_actions(tmp_path):
    body = _toml() + b"""
[settings]
schema = 1

[[settings.groups]]
key = "connection"
label = "Connection"
description = "Where this plugin talks to."

[[settings.fields]]
key = "url"
type = "url"
label = "Server URL"
placeholder = "https://..."
required = true
group = "connection"
default = "https://example.com"

[[settings.fields]]
key = "mode"
type = "choice"
label = "Mode"
choices = ["simple", "advanced"]
default = "simple"

[[settings.fields]]
key = "timeout"
type = "int"
label = "Timeout (s)"
default = 10
min = 1
max = 300
visible_if = [{ field = "mode", equals = "advanced" }]

[[settings.fields]]
key = "token"
type = "password"
label = "API token"
required = true
group = "connection"

[settings.actions.test]
label = "Test connection"
fields = ["url", "token"]
"""
    m = manifest.parse(body, _dir(tmp_path))
    spec = m.settings
    assert spec is not None and spec.schema == 1
    assert [(g.key, g.label, g.description) for g in spec.groups] == [
        ("connection", "Connection", "Where this plugin talks to.")]
    assert [f.key for f in spec.fields] == ["url", "mode", "timeout", "token"]
    assert spec.field("url").default == "https://example.com"
    assert spec.field("mode").choices == ("simple", "advanced")
    assert spec.field("timeout").visible_if[0].to_dict() == {"field": "mode", "equals": "advanced"}
    assert spec.field("token").is_secret and not spec.field("token").has_default
    assert spec.action("test").fields == ("url", "token")


def test_a_notify_block_with_bad_shape_is_refused(tmp_path):
    body = _toml() + b'\n[[notify]]\nkey = "thing"\n'
    with pytest.raises(manifest.PluginError, match=r"\[notify\] must be a table"):
        manifest.parse(body, _dir(tmp_path))


def test_a_ui_manifest_is_parsed_with_a_page_entry_and_card_actions(tmp_path):
    body = _toml() + b"""
[[ui]]
slot = "nav.page"
label = "Energy"
icon = "zap"
permission = "view"

[[ui]]
slot = "printer.card.actions"
action = "power_off"
label = "Power off"
icon = "power"
confirm = "Power off the printer?"
when = "idle"
permission = "printer.control"
"""
    m = manifest.parse(body, _dir(tmp_path))
    assert m.ui.nav_page.label == "Energy" and m.ui.nav_page.icon == "zap"
    assert m.ui.nav_page.permission == "view"
    assert len(m.ui.card_actions) == 1
    action = m.ui.card_actions[0]
    assert (action.action, action.label, action.icon, action.confirm, action.when,
            action.permission) == (
        "power_off", "Power off", "power", "Power off the printer?", "idle", "printer.control")


@pytest.mark.parametrize("block, message", [
    ('slot = "card.action"\nlabel = "X"\npermission = "view"', "unknown UI slot"),
    ('slot = "nav.page"\nlabel = "Energy"', "permission"),
    ('slot = "nav.page"\nlabel = "Energy"\npermission = "teleport"', "unknown permission"),
    ('slot = "nav.page"\npermission = "view"', "label"),
    ('slot = "nav.page"\nlabel = "Energy"\npermission = "view"\ncolour = "red"', "unknown key"),
    ('slot = "nav.page"\nlabel = "Energy"\npermission = "view"\nicon = "rocket"', "unknown icon"),
    ('slot = "printer.card.actions"\nlabel = "Power"\npermission = "printer.control"',
     "action"),
    ('slot = "printer.card.actions"\naction = "power_off"\npermission = "printer.control"',
     "label"),
    ('slot = "printer.card.actions"\naction = "power_off"\nlabel = "Power"',
     "permission"),
    ('slot = "printer.card.actions"\naction = "power_off"\nlabel = "Power"\n'
     'permission = "printer.control"\nwhen = "paused"', "when"),
    ('slot = "printer.card.actions"\naction = "power_off"\nlabel = "'
     + 'x' * 25 + '"\npermission = "printer.control"', "longer than 24"),
    ('slot = "nav.page"\nlabel = "One"\npermission = "view"\n'
     '[[ui]]\nslot = "nav.page"\nlabel = "Two"\npermission = "view"', "one nav.page"),
    ('slot = "printer.card.actions"\naction = "power_off"\nlabel = "One"\n'
     'permission = "printer.control"\n'
     '[[ui]]\nslot = "printer.card.actions"\naction = "power_off"\nlabel = "Two"\n'
     'permission = "printer.control"', "duplicate action"),
])
def test_bad_ui_manifest_entries_are_refused(tmp_path, block, message):
    body = _toml() + ("\n[[ui]]\n" + block + "\n").encode()
    with pytest.raises(manifest.PluginError, match=message):
        manifest.parse(body, _dir(tmp_path))


def test_a_manifest_declares_its_print_start_check(tmp_path):
    body = _toml() + b"""
[[check]]
name = "print_start"
permission = "print.start"
"""
    m = manifest.parse(body, _dir(tmp_path))
    assert [(c.name, c.permission) for c in m.checks] == [("print_start", "print.start")]
    assert m.check("print_start").permission == "print.start"
    assert m.check("other") is None


@pytest.mark.parametrize("block, message", [
    ('name = "print_start"', "permission"),
    ('permission = "print.start"', "name"),
    ('name = "bogus"\npermission = "print.start"', "unknown check"),
    ('name = "print_start"\npermission = "teleport"', "unknown permission"),
    ('name = "print_start"\npermission = "print.start"\nextra = 1', "unknown key"),
    ('name = "print_start"\npermission = "print.start"\n'
     '[[check]]\nname = "print_start"\npermission = "print.start"', "duplicate check"),
])
def test_bad_check_manifest_entries_are_refused(tmp_path, block, message):
    body = _toml() + ("\n[[check]]\n" + block + "\n").encode()
    with pytest.raises(manifest.PluginError, match=message):
        manifest.parse(body, _dir(tmp_path))


def test_check_must_be_a_list_of_tables(tmp_path):
    body = _toml() + b'\n[check]\nname = "print_start"\npermission = "print.start"\n'
    with pytest.raises(manifest.PluginError, match="list of tables"):
        manifest.parse(body, _dir(tmp_path))


def test_a_ui_action_cannot_clash_with_a_settings_action(tmp_path):
    body = _toml() + b"""
[settings]
schema = 1

[settings.actions.test]
label = "Test"

[[ui]]
slot = "printer.card.actions"
action = "test"
label = "Test"
permission = "printer.control"
"""
    with pytest.raises(manifest.PluginError, match="settings action"):
        manifest.parse(body, _dir(tmp_path))


def _settings(body: str, tmp_path):
    return manifest.parse(_toml() + b"\n[settings]\nschema = 1\n" + body.encode(), _dir(tmp_path))


@pytest.mark.parametrize("block, message", [
    ('[[settings.fields]]\nkey = "a"\ntype = "string"\nlabel = "A"\n'
     '[[settings.fields]]\nkey = "a"\ntype = "string"\nlabel = "A2"', "duplicate field"),
    ('[[settings.groups]]\nkey = "g"\nlabel = "G"\n'
     '[[settings.groups]]\nkey = "g"\nlabel = "G2"', "duplicate group"),
    ('[[settings.fields]]\nkey = "Bad"\ntype = "string"\nlabel = "A"', "must match"),
    ('[[settings.fields]]\nkey = "x"\ntype = "colour"\nlabel = "X"', "type must be one of"),
    ('[[settings.fields]]\nkey = "x"\ntype = "choice"\nlabel = "X"', "choices must be a list"),
    ('[[settings.fields]]\nkey = "x"\ntype = "choice"\nlabel = "X"\nchoices = ["a", "a"]', "unique"),
    ('[[settings.fields]]\nkey = "x"\ntype = "choice"\nlabel = "X"\nchoices = ["a"]\ndefault = "b"', "must be one of"),
    ('[[settings.fields]]\nkey = "x"\ntype = "string"\nlabel = "X"\nmin = 1', "min/max"),
    ('[[settings.fields]]\nkey = "x"\ntype = "int"\nlabel = "X"\nmin = 5\nmax = 2', "min must not"),
    ('[[settings.fields]]\nkey = "x"\ntype = "password"\nlabel = "X"\ndefault = "longenough"', "cannot declare a default"),
    ('[[settings.fields]]\nkey = "x"\ntype = "url"\nlabel = "X"\ndefault = "ftp://example.com"', "http:// or https"),
    ('[[settings.fields]]\nkey = "x"\ntype = "url"\nlabel = "X"\ndefault = "https://example.com"\n'
     'visible_if = [{ field = "missing", equals = "yes" }]', "unknown field"),
    ('[[settings.fields]]\nkey = "secret"\ntype = "password"\nlabel = "S"\n'
     '[[settings.fields]]\nkey = "x"\ntype = "string"\nlabel = "X"\n'
     'visible_if = [{ field = "secret", equals = "yes" }]', "cannot read a secret"),
    ('[[settings.fields]]\nkey = "x"\ntype = "string"\nlabel = "X"\n'
     'visible_if = [{ field = "x" }]', "exactly one of equals or in"),
    ('[[settings.fields]]\nkey = "x"\ntype = "string"\nlabel = "X"\ngroup = "missing"', "not a declared group"),
    ('[settings.actions.test]\nlabel = "Test"\nfields = ["missing"]', "unknown field"),
    ('[settings.actions.test]\nlabel = "' + 'x' * 41 + '"', "longer than 40"),
    ('[[settings.fields]]\nkey = "x"\ntype = "string"\nlabel = "' + 'x' * 61 + '"', "longer than 60"),
])
def test_bad_settings_are_refused_with_a_reason(tmp_path, block, message):
    with pytest.raises(manifest.PluginError, match=message):
        _settings(block, tmp_path)


def test_settings_limits_are_enforced(tmp_path):
    fields = "".join(
        f'[[settings.fields]]\nkey = "f{i}"\ntype = "string"\nlabel = "F{i}"\n'
        for i in range(49))
    with pytest.raises(manifest.PluginError, match="at most 48 fields"):
        _settings(fields, tmp_path)
    groups = "".join(
        f'[[settings.groups]]\nkey = "g{i}"\nlabel = "G{i}"\n' for i in range(13))
    with pytest.raises(manifest.PluginError, match="at most 12 groups"):
        _settings(groups, tmp_path)


def test_settings_schema_must_be_a_positive_whole_number(tmp_path):
    for bad in ("0", "\"1\"", "true"):
        body = _toml() + f"\n[settings]\nschema = {bad}\n".encode()
        with pytest.raises(manifest.PluginError, match="schema must be"):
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


def test_a_print_start_check_is_a_registered_signal():
    assert signals.validate("check:print_start") == "check:print_start"
    assert signals.signal("check:print_start").version == 1
    with pytest.raises(signals.BadPayload, match="printer_id"):
        signals.validate_payload("check:print_start", {"source": "queue"})
    with pytest.raises(signals.BadPayload, match="source"):
        signals.validate_payload("check:print_start", {"printer_id": "p1"})


@pytest.mark.parametrize("name", ["event:status_update", "event:*", "lifecycle:booted",
                                  "action:Bad Name", "check:bogus", "check:*",
                                  "print_started", ""])
def test_unknown_or_unqualified_names_are_refused(name):
    with pytest.raises(signals.UnknownSignal):
        signals.validate(name)


def test_the_registry_does_not_carry_the_frame_stream():
    # `status_update` is a frame stream, not an occurrence: plugins follow state.
    assert "status_update" not in signals.EVENTS


# ── [notify] (#144 §8) ──────────────────────────────────────────────────────

NOTIFY_BLOCK = """
[notify]
burst = 2
per_hour = 5

[[notify.templates]]
id = "spool_low"
label = "Spool almost empty"
description = "The spool is running low."
title = "{printer}: spool low"
body = "Only {remaining} g left on {spool} by {plugin}."
priority = "high"
"""


def test_a_notify_manifest_is_parsed_with_limits_templates_and_placeholders(tmp_path):
    m = manifest.parse(_toml() + NOTIFY_BLOCK.encode(), _dir(tmp_path))
    spec = m.notify
    assert spec is not None
    assert (spec.burst, spec.per_hour) == (2, 5)
    assert len(spec.templates) == 1
    template = spec.templates[0]
    assert (template.id, template.label, template.description, template.priority) == (
        "spool_low", "Spool almost empty", "The spool is running low.", "high")
    assert template.title == "{printer}: spool low"
    assert template.variables == ("remaining", "spool")
    assert template.uses_printer is True
    assert spec.template("spool_low") is template and spec.template("other") is None


def test_notify_defaults_priority_and_limits(tmp_path):
    body = _toml() + b"""
[notify]

[[notify.templates]]
id = "one"
label = "One"
title = "T"
body = "B"
"""
    spec = manifest.parse(body, _dir(tmp_path)).notify
    assert spec is not None
    assert (spec.burst, spec.per_hour) == (3, 10)
    assert spec.templates[0].priority == "default"
    assert spec.templates[0].variables == () and not spec.templates[0].uses_printer


def _notify_body(toml_block: str) -> bytes:
    return _toml() + ("\n" + toml_block).encode()


@pytest.mark.parametrize("block, message, ceiling", [
    ("[notify]\nburst = 1\nunknown = 2", "unknown key", None),
    ("[notify]\nburst = 1", "templates is required", None),
    ("[notify]\ntemplates = []", "1-32 templates", None),
    ("[notify]\nburst = 0\n[[notify.templates]]\nid='a'\nlabel='L'\ntitle='T'\nbody='B'",
     "burst must be at least 1", None),
    ("[notify]\nper_hour = 0\n[[notify.templates]]\nid='a'\nlabel='L'\ntitle='T'\nbody='B'",
     "per_hour must be at least 1", None),
    ("[notify]\nburst = 6\nper_hour = 5\n[[notify.templates]]\nid='a'\nlabel='L'\ntitle='T'\nbody='B'",
     "burst must not be greater", None),
    ("[notify]\nburst = true\n[[notify.templates]]\nid='a'\nlabel='L'\ntitle='T'\nbody='B'",
     "burst must be a whole number", None),
    ("[notify]\nper_hour = 61\n[[notify.templates]]\nid='a'\nlabel='L'\ntitle='T'\nbody='B'",
     "per_hour 61 is above the admin ceiling", None),
    ("[notify]\nper_hour = 5\n[[notify.templates]]\nid='a'\nlabel='L'\ntitle='T'\nbody='B'",
     "above the admin ceiling of 4", 4),
])
def test_bad_notify_tables_are_refused(tmp_path, block, message, ceiling):
    with pytest.raises(manifest.PluginError, match=message):
        manifest.parse(_notify_body(block), _dir(tmp_path), notify_ceiling=ceiling)


@pytest.mark.parametrize("fields, message", [
    ('id = "Bad"\nlabel = "L"\ntitle = "T"\nbody = "B"', "templates.id"),
    ('id = "a"\nlabel = "L"\ntitle = "T"\nbody = "B"\nextra = 1', "unknown key"),
    ('id = "a"\ntitle = "T"\nbody = "B"', "label"),
    ('id = "a"\nlabel = "L"\nbody = "B"', "title"),
    ('id = "a"\nlabel = "L"\ntitle = "T"', "body"),
    ('id = "a"\nlabel = "L"\npriority = "bogus"\ntitle = "T"\nbody = "B"', "priority"),
    ('id = "a"\nlabel = "L"\ntitle = "' + "x" * 121 + '"\nbody = "B"', "longer than 120"),
    ('id = "a"\nlabel = "L"\ntitle = "T"\nbody = "' + "x" * 501 + '"', "longer than 500"),
    ('id = "a"\nlabel = "' + "x" * 61 + '"\ntitle = "T"\nbody = "B"', "longer than 60"),
    ('id = "a"\nlabel = "L"\ndescription = "' + "x" * 301 + '"\ntitle = "T"\nbody = "B"',
     "longer than 300"),
])
def test_bad_notify_templates_are_refused(tmp_path, fields, message):
    block = "[notify]\n[[notify.templates]]\n" + fields
    with pytest.raises(manifest.PluginError, match=message):
        manifest.parse(_notify_body(block), _dir(tmp_path))


def test_duplicate_notify_template_ids_are_refused(tmp_path):
    block = """
[notify]

[[notify.templates]]
id = "a"
label = "One"
title = "T"
body = "B"

[[notify.templates]]
id = "a"
label = "Two"
title = "T"
body = "B"
"""
    with pytest.raises(manifest.PluginError, match="duplicate template id"):
        manifest.parse(_notify_body(block), _dir(tmp_path))


@pytest.mark.parametrize("text", [
    "{x.__class__}", "{x:>10}", "{x[0]}", "{{x}}", "{}", "{0}", "{x", "x}",
    "{X}", "{x-y}", "{ x }",
])
def test_bad_notify_placeholders_are_refused(tmp_path, text):
    block = ("[notify]\n[[notify.templates]]\nid='a'\nlabel='L'\n"
             f"title='{text}'\nbody='B'")
    with pytest.raises(manifest.PluginError, match=r"placeholder|unclosed|unmatched"):
        manifest.parse(_notify_body(block), _dir(tmp_path))


@pytest.mark.parametrize("text", [
    "javascript:alert(1)", "data:text/plain,x", "http://example.com/x",
    "ftp://example.com/x", "file:/etc/passwd", "mailto:x@example.com",
    "vbscript:msgbox(1)", "//evil.example/x", "https:no-slashes",
])
def test_notify_links_must_be_https(tmp_path, text):
    block = ("[notify]\n[[notify.templates]]\nid='a'\nlabel='L'\n"
             f"title='See {text}'\nbody='B'")
    with pytest.raises(manifest.PluginError, match="https://"):
        manifest.parse(_notify_body(block), _dir(tmp_path))
    ok = manifest.parse(_notify_body(block.replace(text, "https://example.com/x")),
                        _dir(tmp_path))
    assert ok.notify is not None


@pytest.mark.parametrize("text", ["<b>bold</b>", "<script>alert(1)</script>",
                                  "<!-- comment -->", "&amp;", "&#x6a;"])
def test_notify_html_is_refused(tmp_path, text):
    block = ("[notify]\n[[notify.templates]]\nid='a'\nlabel='L'\n"
             f"title='T'\nbody='{text}'")
    with pytest.raises(manifest.PluginError, match="HTML"):
        manifest.parse(_notify_body(block), _dir(tmp_path))


def test_more_than_20_placeholder_variables_are_refused(tmp_path):
    placeholders = " ".join(f"{{v{i}}}" for i in range(21))
    block = ("[notify]\n[[notify.templates]]\nid='a'\nlabel='L'\n"
             f"title='T'\nbody='{placeholders}'")
    with pytest.raises(manifest.PluginError, match="at most 20"):
        manifest.parse(_notify_body(block), _dir(tmp_path))


def test_more_than_32_notify_templates_are_refused(tmp_path):
    parts = ["[notify]"]
    for i in range(33):
        parts.append(f"[[notify.templates]]\nid='t{i}'\nlabel='L'\ntitle='T'\nbody='B'")
    with pytest.raises(manifest.PluginError, match="1-32 templates"):
        manifest.parse(_notify_body("\n".join(parts)), _dir(tmp_path))


def test_reserved_and_variable_placeholders_are_kept_apart(tmp_path):
    block = """
[notify]

[[notify.templates]]
id = "a"
label = "L"
title = "{plugin} on {printer}"
body = "Value {value}"
"""
    template = manifest.parse(_notify_body(block), _dir(tmp_path)).notify.templates[0]  # type: ignore[union-attr]
    assert template.uses_printer is True
    assert template.variables == ("value",)
