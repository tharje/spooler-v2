"""A plugin's ``plugin.toml``: what it is, which API it speaks and what it needs.

The manifest is the whole declaration (the draft's §1). It names no printer
type and no core module; requirements are capability names from
`capabilities.py` and other plugin ids. Everything here is pure: parsing and
validation only, so the loader, the activation report and the examples share
one definition.
"""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

import capabilities
import users

from . import signals
from . import ui as ui_mod

#: The API versions this build can load. A plugin declares one; a mismatch is refused.
SUPPORTED_API_VERSIONS = frozenset({1})

MANIFEST_NAME = "plugin.toml"
DEFAULT_ENTRY = "plugin.py"
MAX_ID_LEN = 40
ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,38}[a-z0-9]")
MAX_NAME_LEN = 80

REQUIRED_KEYS = ("id", "name", "version", "api_version")
KNOWN_KEYS = frozenset({*REQUIRED_KEYS, "entry", "requires", "settings", "ui", "check", "notify"})

SETTINGS_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
SETTINGS_TYPES = frozenset({"string", "url", "int", "float", "bool", "choice", "password"})
MAX_FIELDS = 48
MAX_GROUPS = 12
MAX_CHOICES = 32
MAX_LABEL = 60
MAX_HELP = 300
MAX_ACTION_LABEL = 40
MAX_SECRET_FIELDS = 32
MAX_SECRET_LEN = 4096
MIN_SECRET_LEN = 6
_UNSET = object()

#: [notify] (the draft's §8): templates and this plugin's own rate limits.
NOTIFY_TEMPLATE_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
NOTIFY_VARIABLE_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
NOTIFY_PLACEHOLDER_RE = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
NOTIFY_PRIORITIES = frozenset({"low", "default", "high", "urgent"})
RESERVED_PLACEHOLDERS = frozenset({"printer", "plugin"})
DEFAULT_NOTIFY_BURST = 3
DEFAULT_NOTIFY_PER_HOUR = 10
DEFAULT_NOTIFY_CEILING = 60
MAX_NOTIFY_TEMPLATES = 32
MAX_NOTIFY_LABEL = 60
MAX_NOTIFY_DESCRIPTION = 300
MAX_NOTIFY_TITLE = 120
MAX_NOTIFY_BODY = 500
MAX_NOTIFY_VARIABLES = 20
MAX_NOTIFY_VARIABLE_STR = 200
MAX_NOTIFY_IMAGE_BYTES = 2 * 1024 * 1024
_UNSAFE_LINK_RE = re.compile(r"(?i)\b(?:javascript|data)\s*:")
_URL_SCHEME_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*):(?=\S)")
_PROTOCOL_RELATIVE_RE = re.compile(r"(?<![:/])//[^\s]+")
_HTML_TAG_RE = re.compile(
    r"(?is)<\s*/?\s*[a-z][a-z0-9-]*(?:\s[^<>]*)?/?>|<!--.*?-->")
_HTML_ENTITY_RE = re.compile(r"&(?:#[0-9]+|#x[0-9a-f]+|[a-z][a-z0-9]+);", re.I)


@dataclass(frozen=True)
class SettingsGroup:
    key: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class VisibilityCondition:
    field: str
    equals: object = _UNSET
    in_values: tuple | None = None

    def to_dict(self) -> dict:
        out: dict = {"field": self.field}
        if self.in_values is not None:
            out["in"] = list(self.in_values)
        else:
            out["equals"] = self.equals
        return out


@dataclass(frozen=True)
class SettingField:
    key: str
    type: str
    label: str
    help: str = ""
    placeholder: str = ""
    required: bool = False
    default: object = _UNSET
    choices: tuple[str, ...] = ()
    min: int | float | None = None
    max: int | float | None = None
    group: str | None = None
    visible_if: tuple[VisibilityCondition, ...] = ()

    @property
    def is_secret(self) -> bool:
        return self.type == "password"

    @property
    def has_default(self) -> bool:
        return self.default is not _UNSET


@dataclass(frozen=True)
class SettingsAction:
    key: str
    label: str
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class CheckSpec:
    name: str
    permission: str


@dataclass(frozen=True)
class NotifyTemplate:
    id: str
    label: str
    description: str
    title: str
    body: str
    priority: str = "default"
    #: Non-reserved placeholders the intent must supply, in declaration order.
    variables: tuple[str, ...] = ()
    uses_printer: bool = False


@dataclass(frozen=True)
class NotifySpec:
    burst: int = DEFAULT_NOTIFY_BURST
    per_hour: int = DEFAULT_NOTIFY_PER_HOUR
    templates: tuple[NotifyTemplate, ...] = ()

    def template(self, template_id: str) -> NotifyTemplate | None:
        return next((t for t in self.templates if t.id == template_id), None)


@dataclass(frozen=True)
class SettingsSpec:
    schema: int
    groups: tuple[SettingsGroup, ...] = ()
    fields: tuple[SettingField, ...] = ()
    actions: tuple[SettingsAction, ...] = ()

    def field(self, key: str) -> SettingField | None:
        return next((f for f in self.fields if f.key == key), None)

    def action(self, key: str) -> SettingsAction | None:
        return next((a for a in self.actions if a.key == key), None)


class PluginError(ValueError):
    """A manifest or plugin the loader refuses, with a message a person can act on."""


@dataclass(frozen=True)
class Manifest:
    """One validated plugin declaration."""

    id: str
    name: str
    version: str
    api_version: int
    entry: str                 # relative to `directory`, validated to stay inside it
    requires: tuple[str, ...]  # qualified capabilities and `plugin:<id>` entries
    directory: Path
    settings: SettingsSpec | None = None
    ui: ui_mod.UISpec = field(default_factory=ui_mod.UISpec)
    checks: tuple[CheckSpec, ...] = ()
    notify: NotifySpec | None = None

    @property
    def entry_path(self) -> Path:
        return self.directory / self.entry

    @property
    def plugin_requires(self) -> tuple[str, ...]:
        """The other plugins this one needs, in declaration order."""
        return tuple(r[len("plugin:"):] for r in self.requires if r.startswith("plugin:"))

    @property
    def capability_requires(self) -> tuple[str, ...]:
        """The printer and file capabilities this one needs."""
        return tuple(r for r in self.requires if r.split(".", 1)[0] in ("printer", "file"))

    def check(self, name: str) -> CheckSpec | None:
        return next((c for c in self.checks if c.name == name), None)


def load(directory: Path, *, notify_ceiling: int | None = None) -> Manifest:
    """Read and validate ``<directory>/plugin.toml``."""
    directory = Path(directory)
    path = directory / MANIFEST_NAME
    if not path.is_file():
        raise PluginError(f"{directory} has no {MANIFEST_NAME}")
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise PluginError(f"could not read {path}: {e}") from e
    return parse(raw, directory, notify_ceiling=notify_ceiling)


def parse(raw: bytes, directory: Path, *, notify_ceiling: int | None = None) -> Manifest:
    """Validate manifest bytes for a plugin that lives in `directory`."""
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise PluginError(f"{directory / MANIFEST_NAME} is not valid TOML: {e}") from e
    if not isinstance(data, dict):
        raise PluginError(f"{directory / MANIFEST_NAME} must be a table of keys")

    _refuse_unknown_keys(data, directory)
    for key in REQUIRED_KEYS:
        if key not in data:
            raise PluginError(f"{directory / MANIFEST_NAME} has no {key!r}")

    plugin_id = data["id"]
    if not isinstance(plugin_id, str):
        raise PluginError("id must be a string")
    plugin_id = plugin_id.strip()
    if not ID_RE.fullmatch(plugin_id):
        raise PluginError(
            f"invalid plugin id {plugin_id!r}: lowercase letters, digits, '_' and '-', "
            f"2-{MAX_ID_LEN} characters, starting and ending with a letter or digit")

    name = _text(data["name"], "name", MAX_NAME_LEN)
    version = _text(data["version"], "version", 40)
    if any(c.isspace() for c in version):
        raise PluginError(f"invalid version {version!r}: no spaces")

    api_version = data["api_version"]
    if isinstance(api_version, bool) or not isinstance(api_version, int):
        raise PluginError("api_version must be a whole number")
    if api_version not in SUPPORTED_API_VERSIONS:
        supported = ", ".join(str(v) for v in sorted(SUPPORTED_API_VERSIONS))
        raise PluginError(
            f"{plugin_id!r} declares api_version {api_version}; this Spooler supports {supported}")

    entry = _entry(data.get("entry", DEFAULT_ENTRY), directory)
    requires = _requires(data.get("requires", []), plugin_id)
    settings = _settings(data["settings"], directory) if "settings" in data else None
    settings_actions = {a.key for a in settings.actions} if settings is not None else set()
    checks = _checks(data.get("check", []), directory)
    try:
        ui = ui_mod.parse_manifest_ui(data.get("ui", []), settings_actions, directory)
    except ui_mod.UIError as e:
        raise PluginError(str(e)) from e
    notify = (_notify(data["notify"], directory, notify_ceiling)
              if "notify" in data else None)

    return Manifest(id=plugin_id, name=name, version=version, api_version=api_version,
                    entry=entry, requires=requires, directory=directory, settings=settings,
                    ui=ui, checks=checks, notify=notify)


def _refuse_unknown_keys(data: dict, directory: Path) -> None:
    for key in data:
        if key in KNOWN_KEYS:
            continue
        raise PluginError(f"{directory / MANIFEST_NAME}: unknown key {key!r}")


def _text(value, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise PluginError(f"{field} must be a string")
    text = value.strip()
    if not text:
        raise PluginError(f"{field} must not be empty")
    if len(text) > limit:
        raise PluginError(f"{field} is longer than {limit} characters")
    return text


def _entry(value, directory: Path) -> str:
    if not isinstance(value, str):
        raise PluginError("entry must be a string")
    entry = value.strip()
    if not entry:
        raise PluginError("entry must not be empty")
    relative = Path(entry)
    if relative.is_absolute() or ".." in relative.parts:
        raise PluginError(f"entry {entry!r} must stay inside the plugin directory")
    if relative.suffix != ".py":
        raise PluginError(f"entry {entry!r} must be a .py file")
    candidate = (directory / relative).resolve()
    if directory.resolve() not in candidate.parents:
        raise PluginError(f"entry {entry!r} must stay inside the plugin directory")
    if not candidate.is_file():
        raise PluginError(f"entry {entry!r} does not exist")
    return relative.as_posix()


def _requires(value, plugin_id: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise PluginError("requires must be a list of names")
    out: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise PluginError("requires must contain only strings")
        name = raw.strip()
        if name in out:
            raise PluginError(f"requires lists {name!r} twice")
        if name.startswith("plugin:"):
            other = name[len("plugin:"):]
            if not ID_RE.fullmatch(other):
                raise PluginError(f"invalid plugin requirement {name!r}")
            if other == plugin_id:
                raise PluginError("a plugin cannot require itself")
        elif name.partition(".")[0] in ("printer", "file") and name.partition(".")[2]:
            if capabilities.get(name) is None:
                raise PluginError(f"{name!r} is not a known capability (see capabilities.py)")
        else:
            raise PluginError(
                f"requires entry {name!r} must be a printer/file capability or 'plugin:<id>'")
        out.append(name)
    return tuple(out)


# ── [[check]] ────────────────────────────────────────────────────────────────

def _checks(raw, directory: Path) -> tuple[CheckSpec, ...]:
    where = f"{directory / MANIFEST_NAME} [[check]]"
    if not isinstance(raw, list):
        raise PluginError(f"{where} must be a list of tables")
    out: list[CheckSpec] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise PluginError(f"{where} must contain tables")
        _only_keys(item, {"name", "permission"}, where)
        name = item.get("name")
        if name is None:
            raise PluginError(f"{where} needs a name")
        if not isinstance(name, str) or name not in signals.CHECKS:
            known = ", ".join(sorted(signals.CHECKS))
            raise PluginError(f"{where}: unknown check {name!r}; known checks: {known}")
        if name in seen:
            raise PluginError(f"{where}: duplicate check {name!r}")
        seen.add(name)
        permission = item.get("permission")
        if not isinstance(permission, str) or permission not in users.PERMISSION_KEYS:
            raise PluginError(
                f"{where}.permission: unknown permission {permission!r}; must be one of "
                f"{', '.join(users.PERMISSION_KEYS)}")
        out.append(CheckSpec(name=name, permission=permission))
    return tuple(out)


# ── [settings] ───────────────────────────────────────────────────────────────

def _settings(raw, directory: Path) -> SettingsSpec:
    where = f"{directory / MANIFEST_NAME} [settings]"
    if not isinstance(raw, dict):
        raise PluginError(f"{where} must be a table")
    _only_keys(raw, {"schema", "groups", "fields", "actions"}, where)
    if "schema" not in raw:
        raise PluginError(f"{where} needs schema")
    schema = raw["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int) or schema < 1:
        raise PluginError(f"{where}.schema must be a whole number >= 1")

    groups_raw = raw.get("groups", [])
    fields_raw = raw.get("fields", [])
    actions_raw = raw.get("actions", {})
    if not isinstance(groups_raw, list):
        raise PluginError(f"{where}.groups must be a list of tables")
    if not isinstance(fields_raw, list):
        raise PluginError(f"{where}.fields must be a list of tables")
    if not isinstance(actions_raw, dict):
        raise PluginError(f"{where}.actions must be a table of actions")
    if len(groups_raw) > MAX_GROUPS:
        raise PluginError(f"{where}: at most {MAX_GROUPS} groups")
    if len(fields_raw) > MAX_FIELDS:
        raise PluginError(f"{where}: at most {MAX_FIELDS} fields")

    groups: list[SettingsGroup] = []
    group_keys: set[str] = set()
    for item in groups_raw:
        if not isinstance(item, dict):
            raise PluginError(f"{where}.groups must contain tables")
        gwhere = f"{where}.groups"
        _only_keys(item, {"key", "label", "description"}, gwhere)
        key = _settings_key(item.get("key"), f"{gwhere}.key")
        if key in group_keys:
            raise PluginError(f"{gwhere}: duplicate group key {key!r}")
        group_keys.add(key)
        label = _bounded_text(item.get("label"), f"{gwhere}.{key}.label", MAX_LABEL)
        description = _optional_text(item.get("description"), f"{gwhere}.{key}.description", MAX_HELP)
        groups.append(SettingsGroup(key, label, description))

    fields: list[SettingField] = []
    field_keys: set[str] = set()
    secret_count = 0
    for item in fields_raw:
        if not isinstance(item, dict):
            raise PluginError(f"{where}.fields must contain tables")
        fwhere = f"{where}.fields"
        _only_keys(item, {
            "key", "type", "label", "help", "placeholder", "required", "default",
            "choices", "min", "max", "group", "visible_if",
        }, fwhere)
        key = _settings_key(item.get("key"), f"{fwhere}.key")
        if key in field_keys:
            raise PluginError(f"{fwhere}: duplicate field key {key!r}")
        field_keys.add(key)
        fwhere = f"{where}.field {key!r}"

        ftype = item.get("type")
        if ftype not in SETTINGS_TYPES:
            raise PluginError(
                f"{fwhere}: type must be one of {', '.join(sorted(SETTINGS_TYPES))}")
        label = _bounded_text(item.get("label"), f"{fwhere}.label", MAX_LABEL)
        help_text = _optional_text(item.get("help"), f"{fwhere}.help", MAX_HELP)
        placeholder = _optional_text(item.get("placeholder"), f"{fwhere}.placeholder", 300)
        required = item.get("required", False)
        if not isinstance(required, bool):
            raise PluginError(f"{fwhere}.required must be true or false")
        group = item.get("group")
        if group is not None and (not isinstance(group, str) or group not in group_keys):
            raise PluginError(f"{fwhere}.group {group!r} is not a declared group")

        choices: tuple[str, ...] = ()
        if ftype == "choice":
            raw_choices = item.get("choices")
            if not isinstance(raw_choices, list) or not 1 <= len(raw_choices) <= MAX_CHOICES:
                raise PluginError(
                    f"{fwhere}.choices must be a list of 1-{MAX_CHOICES} strings")
            if any(not isinstance(c, str) or not c for c in raw_choices):
                raise PluginError(f"{fwhere}.choices must contain non-empty strings")
            if len(set(raw_choices)) != len(raw_choices):
                raise PluginError(f"{fwhere}.choices must be unique")
            choices = tuple(raw_choices)
        elif "choices" in item:
            raise PluginError(f"{fwhere}: choices is only valid on a choice field")

        minimum = maximum = None
        if "min" in item or "max" in item:
            if ftype not in ("int", "float"):
                raise PluginError(f"{fwhere}: min/max are only valid on int and float fields")
            minimum = _number(item.get("min"), f"{fwhere}.min", ftype) if "min" in item else None
            maximum = _number(item.get("max"), f"{fwhere}.max", ftype) if "max" in item else None
            if minimum is not None and maximum is not None and minimum > maximum:
                raise PluginError(f"{fwhere}: min must not be greater than max")

        if ftype == "password":
            secret_count += 1
            if "default" in item:
                raise PluginError(f"{fwhere}: a password field cannot declare a default")

        conditions = _visible_if(item.get("visible_if", []), fwhere)
        field = SettingField(
            key=key, type=ftype, label=label, help=help_text, placeholder=placeholder,
            required=required, choices=choices, min=minimum, max=maximum, group=group,
            visible_if=conditions)
        if "default" in item:
            field = replace(field, default=validate_value(field, item["default"]))
        fields.append(field)

    if secret_count > MAX_SECRET_FIELDS:
        raise PluginError(f"{where}: at most {MAX_SECRET_FIELDS} password fields")

    by_key = {f.key: f for f in fields}
    for field in fields:
        for condition in field.visible_if:
            target = by_key.get(condition.field)
            if target is None:
                raise PluginError(
                    f"{where}.field {field.key!r}: visible_if names unknown field {condition.field!r}")
            if target.is_secret:
                raise PluginError(
                    f"{where}.field {field.key!r}: visible_if cannot read a secret field")
            values = condition.in_values if condition.in_values is not None else (condition.equals,)
            for value in values:
                try:
                    validate_value(target, value)
                except PluginError as e:
                    raise PluginError(
                        f"{where}.field {field.key!r}: visible_if {e}") from e

    actions: list[SettingsAction] = []
    for key, item in actions_raw.items():
        if not isinstance(key, str):
            raise PluginError(f"{where}.actions keys must be strings")
        if not signals.ACTION_RE.fullmatch(key):
            raise PluginError(f"{where}.actions: invalid action key {key!r}")
        awhere = f"{where}.actions.{key}"
        if not isinstance(item, dict):
            raise PluginError(f"{awhere} must be a table")
        _only_keys(item, {"label", "fields"}, awhere)
        label = _bounded_text(item.get("label"), f"{awhere}.label", MAX_ACTION_LABEL)
        raw_fields = item.get("fields", [])
        if not isinstance(raw_fields, list):
            raise PluginError(f"{awhere}.fields must be a list of field names")
        action_fields: list[str] = []
        for name in raw_fields:
            if not isinstance(name, str) or name not in by_key:
                raise PluginError(f"{awhere}.fields names unknown field {name!r}")
            if name in action_fields:
                raise PluginError(f"{awhere}.fields lists {name!r} twice")
            action_fields.append(name)
        actions.append(SettingsAction(key=key, label=label, fields=tuple(action_fields)))

    return SettingsSpec(schema=schema, groups=tuple(groups), fields=tuple(fields),
                        actions=tuple(actions))


def _only_keys(data: dict, allowed: set[str], where: str) -> None:
    for key in data:
        if key not in allowed:
            raise PluginError(f"{where}: unknown key {key!r}")


def _settings_key(value, where: str) -> str:
    if not isinstance(value, str) or not SETTINGS_KEY_RE.fullmatch(value):
        raise PluginError(
            f"{where} must match [a-z][a-z0-9_]{{0,39}} (got {value!r})")
    return value


def _bounded_text(value, where: str, limit: int) -> str:
    if not isinstance(value, str):
        raise PluginError(f"{where} must be a string")
    text = value.strip()
    if not text:
        raise PluginError(f"{where} must not be empty")
    if len(text) > limit:
        raise PluginError(f"{where} is longer than {limit} characters")
    return text


def _optional_text(value, where: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PluginError(f"{where} must be a string")
    text = value.strip()
    if len(text) > limit:
        raise PluginError(f"{where} is longer than {limit} characters")
    return text


def _number(value, where: str, ftype: str):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PluginError(f"{where} must be a number")
    if ftype == "int" and not isinstance(value, int):
        raise PluginError(f"{where} must be a whole number")
    if isinstance(value, float) and not math.isfinite(value):
        raise PluginError(f"{where} must be a finite number")
    return value


def _visible_if(raw, where: str) -> tuple[VisibilityCondition, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PluginError(f"{where}.visible_if must be a list of conditions")
    out: list[VisibilityCondition] = []
    for item in raw:
        if not isinstance(item, dict):
            raise PluginError(f"{where}.visible_if must contain tables")
        _only_keys(item, {"field", "equals", "in"}, f"{where}.visible_if")
        target = item.get("field")
        if not isinstance(target, str) or not target:
            raise PluginError(f"{where}.visible_if needs a field")
        has_equals = "equals" in item
        has_in = "in" in item
        if has_equals == has_in:
            raise PluginError(
                f"{where}.visible_if condition on {target!r} needs exactly one of equals or in")
        if has_in:
            values = item["in"]
            if not isinstance(values, list) or not values:
                raise PluginError(f"{where}.visible_if.in on {target!r} must be a non-empty list")
            out.append(VisibilityCondition(target, in_values=tuple(values)))
        else:
            out.append(VisibilityCondition(target, equals=item["equals"]))
    return tuple(out)


# ── [notify] ────────────────────────────────────────────────────────────────

def _notify(raw, directory: Path, ceiling: int | None) -> NotifySpec:
    where = f"{directory / MANIFEST_NAME} [notify]"
    if not isinstance(raw, dict):
        raise PluginError(f"{where} must be a table")
    _only_keys(raw, {"burst", "per_hour", "templates"}, where)
    burst = _notify_int(raw.get("burst", DEFAULT_NOTIFY_BURST), f"{where}.burst")
    per_hour = _notify_int(raw.get("per_hour", DEFAULT_NOTIFY_PER_HOUR), f"{where}.per_hour")
    if burst < 1:
        raise PluginError(f"{where}.burst must be at least 1")
    if per_hour < 1:
        raise PluginError(f"{where}.per_hour must be at least 1")
    if burst > per_hour:
        raise PluginError(f"{where}: burst must not be greater than per_hour")
    limit = DEFAULT_NOTIFY_CEILING if ceiling is None else ceiling
    if per_hour > limit:
        raise PluginError(
            f"{where}: per_hour {per_hour} is above the admin ceiling of {limit} per hour")

    templates_raw = raw.get("templates")
    if templates_raw is None:
        raise PluginError(f"{where}: templates is required")
    if not isinstance(templates_raw, list):
        raise PluginError(f"{where}.templates must be a list of tables")
    if not 1 <= len(templates_raw) <= MAX_NOTIFY_TEMPLATES:
        raise PluginError(f"{where}.templates must declare 1-{MAX_NOTIFY_TEMPLATES} templates")

    templates: list[NotifyTemplate] = []
    seen: set[str] = set()
    for item in templates_raw:
        if not isinstance(item, dict):
            raise PluginError(f"{where}.templates must contain tables")
        tid = item.get("id")
        if not isinstance(tid, str) or not NOTIFY_TEMPLATE_ID_RE.fullmatch(tid):
            raise PluginError(
                f"{where}.templates.id must match [a-z][a-z0-9_]{{0,39}} (got {tid!r})")
        if tid in seen:
            raise PluginError(f"{where}.templates: duplicate template id {tid!r}")
        seen.add(tid)
        twhere = f"{where}.templates.{tid}"
        _only_keys(item, {"id", "label", "description", "title", "body", "priority"}, twhere)
        label = _bounded_text(item.get("label"), f"{twhere}.label", MAX_NOTIFY_LABEL)
        description = _optional_text(item.get("description"), f"{twhere}.description",
                                     MAX_NOTIFY_DESCRIPTION)
        title = _bounded_text(item.get("title"), f"{twhere}.title", MAX_NOTIFY_TITLE)
        body = _bounded_text(item.get("body"), f"{twhere}.body", MAX_NOTIFY_BODY)
        priority = item.get("priority", "default")
        if not isinstance(priority, str) or priority not in NOTIFY_PRIORITIES:
            raise PluginError(
                f"{twhere}.priority must be one of {', '.join(sorted(NOTIFY_PRIORITIES))}")
        title_names = parse_notify_placeholders(title, f"{twhere}.title")
        body_names = parse_notify_placeholders(body, f"{twhere}.body")
        for field_name, text in (("title", title), ("body", body)):
            problem = notify_text_problem(text)
            if problem is not None:
                raise PluginError(f"{twhere}.{field_name}: {problem}")
        names = tuple(dict.fromkeys((*title_names, *body_names)))
        variables = tuple(n for n in names if n not in RESERVED_PLACEHOLDERS)
        if len(variables) > MAX_NOTIFY_VARIABLES:
            raise PluginError(
                f"{twhere}: at most {MAX_NOTIFY_VARIABLES} placeholder variables")
        templates.append(NotifyTemplate(
            id=tid, label=label, description=description, title=title, body=body,
            priority=priority, variables=variables, uses_printer="printer" in names))

    return NotifySpec(burst=burst, per_hour=per_hour, templates=tuple(templates))


def _notify_int(value, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PluginError(f"{where} must be a whole number")
    return value


def parse_notify_placeholders(text: str, where: str) -> tuple[str, ...]:
    """Validate a template string's `{name}` placeholders and return their names."""
    names: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "{":
            end = text.find("}", i + 1)
            if end == -1:
                raise PluginError(f"{where}: unclosed '{{' in template")
            inner = text[i + 1:end]
            if not NOTIFY_VARIABLE_RE.fullmatch(inner):
                raise PluginError(
                    f"{where}: invalid placeholder {{{inner}}}; use {{name}} with lowercase "
                    "letters, digits and _ only (no formatting or attribute access)")
            if inner not in names:
                names.append(inner)
            i = end + 1
        elif ch == "}":
            raise PluginError(f"{where}: unmatched '}}' in template")
        else:
            i += 1
    return tuple(names)


def notify_text_problem(text: str) -> str | None:
    """Why `text` is not allowed as notification prose, or None when it is.

    Notification text is plain text (no HTML), and a link in it must be
    `https://`."""
    if _HTML_TAG_RE.search(text) or _HTML_ENTITY_RE.search(text):
        return "HTML is not allowed in notification text"
    if _UNSAFE_LINK_RE.search(text):
        return "links must be https:// (javascript: and data: are not allowed)"
    for match in _URL_SCHEME_RE.finditer(text):
        scheme = match.group(1).lower()
        if scheme != "https" or not text[match.end():].startswith("//"):
            return f"links must be https:// (got {match.group(0)})"
    if _PROTOCOL_RELATIVE_RE.search(text):
        return "links must be https://"
    return None


def render_notify_text(template: str, fields: dict) -> str:
    """Replace validated `{name}` placeholders with their field values."""
    return NOTIFY_PLACEHOLDER_RE.sub(lambda match: str(fields[match.group(1)]), template)


def validate_value(field: SettingField, value):
    """Validate one value for `field`; return the normalised value or raise PluginError."""
    where = f"field {field.key!r}"
    if field.type == "bool":
        if not isinstance(value, bool):
            raise PluginError(f"{where}: must be true or false")
        return value
    if field.type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise PluginError(f"{where}: must be a whole number")
        if field.min is not None and value < field.min:
            raise PluginError(f"{where}: must be at least {field.min}")
        if field.max is not None and value > field.max:
            raise PluginError(f"{where}: must be at most {field.max}")
        return value
    if field.type == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PluginError(f"{where}: must be a number")
        number = float(value)
        if not math.isfinite(number):
            raise PluginError(f"{where}: must be a finite number")
        if field.min is not None and number < field.min:
            raise PluginError(f"{where}: must be at least {field.min}")
        if field.max is not None and number > field.max:
            raise PluginError(f"{where}: must be at most {field.max}")
        return number
    if field.type == "string":
        if not isinstance(value, str):
            raise PluginError(f"{where}: must be a string")
        if field.required and not value:
            raise PluginError(f"{where}: is required")
        return value
    if field.type == "url":
        if not isinstance(value, str):
            raise PluginError(f"{where}: must be a URL")
        if not value:
            if field.required:
                raise PluginError(f"{where}: is required")
            return ""
        if any(ch.isspace() or ord(ch) < 32 for ch in value):
            raise PluginError(f"{where}: must be a URL without spaces or control characters")
        try:
            parsed = urlsplit(value)
        except ValueError as e:
            raise PluginError(f"{where}: is not a valid URL ({e})") from e
        if parsed.scheme not in ("http", "https"):
            raise PluginError(f"{where}: URL must start with http:// or https://")
        if not parsed.netloc:
            raise PluginError(f"{where}: not a valid URL")
        return value
    if field.type == "choice":
        if value not in field.choices:
            raise PluginError(f"{where}: must be one of {', '.join(field.choices)}")
        return value
    if field.type == "password":
        if not isinstance(value, str):
            raise PluginError(f"{where}: must be a string")
        if len(value) < MIN_SECRET_LEN:
            raise PluginError(f"{where}: must be at least {MIN_SECRET_LEN} characters")
        if len(value) > MAX_SECRET_LEN:
            raise PluginError(f"{where}: must be at most {MAX_SECRET_LEN} bytes")
        if len(value.encode("utf-8")) > MAX_SECRET_LEN:
            raise PluginError(f"{where}: must be at most {MAX_SECRET_LEN} bytes")
        return value
    raise PluginError(f"{where}: unsupported type {field.type!r}")
