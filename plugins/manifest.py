"""A plugin's ``plugin.toml``: what it is, which API it speaks and what it needs.

The manifest is the whole declaration (the draft's §1). It names no printer
type and no core module; requirements are capability names from
`capabilities.py` and other plugin ids. Everything here is pure: parsing and
validation only, so the loader, the activation report and the examples share
one definition.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

import capabilities

#: The API versions this build can load. A plugin declares one; a mismatch is refused.
SUPPORTED_API_VERSIONS = frozenset({1})

MANIFEST_NAME = "plugin.toml"
DEFAULT_ENTRY = "plugin.py"
MAX_ID_LEN = 40
ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,38}[a-z0-9]")
MAX_NAME_LEN = 80

REQUIRED_KEYS = ("id", "name", "version", "api_version")
KNOWN_KEYS = frozenset({*REQUIRED_KEYS, "entry", "requires"})
#: Declared in the draft but accepted only in round two (reviewed separately).
ROUND_TWO_KEYS = {"settings": "settings", "ui": "UI slots", "notify": "notification templates"}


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


def load(directory: Path) -> Manifest:
    """Read and validate ``<directory>/plugin.toml``."""
    directory = Path(directory)
    path = directory / MANIFEST_NAME
    if not path.is_file():
        raise PluginError(f"{directory} has no {MANIFEST_NAME}")
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise PluginError(f"could not read {path}: {e}") from e
    return parse(raw, directory)


def parse(raw: bytes, directory: Path) -> Manifest:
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

    return Manifest(id=plugin_id, name=name, version=version, api_version=api_version,
                    entry=entry, requires=requires, directory=directory)


def _refuse_unknown_keys(data: dict, directory: Path) -> None:
    for key in data:
        if key in KNOWN_KEYS:
            continue
        if key in ROUND_TWO_KEYS:
            raise PluginError(
                f"{directory / MANIFEST_NAME}: the [{key}] block ({ROUND_TWO_KEYS[key]}) is "
                f"reviewed in round two and is not part of api_version 1 yet")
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
