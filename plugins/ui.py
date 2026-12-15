"""The plugin UI contract, contract 1 (#144 §6 / #182).

The core owns the vocabulary: six slots, a small allowlist of plain-data
components, tones, icons and the permission names. Plugins declare static
entries in ``plugin.toml`` and set live items through ``core.ui``; nothing here
renders markup or reaches the browser directly. The host filters these items
per user and printer and turns them into ``/api/ui`` and ``ui_update``.
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import users

from . import signals

CONTRACT = 1

SETTINGS_PLUGIN = "settings.plugin"
NAV_PAGE = "nav.page"
CARD_ACTIONS = "printer.card.actions"
CARD_STATUS = "printer.card.status"
PRINT_FACTS = "print.page.facts"
PRINT_SECTION = "print.page.section"

SLOTS = (
    SETTINGS_PLUGIN, NAV_PAGE, CARD_ACTIONS, CARD_STATUS, PRINT_FACTS, PRINT_SECTION,
)
LIVE_SLOTS = frozenset({
    SETTINGS_PLUGIN, NAV_PAGE, CARD_STATUS, PRINT_FACTS, PRINT_SECTION,
})
SLOT_CONTEXT = {
    SETTINGS_PLUGIN: "main",
    NAV_PAGE: "main",
    CARD_ACTIONS: "printer",
    CARD_STATUS: "printer",
    PRINT_FACTS: "print",
    PRINT_SECTION: "print",
}
SLOT_COMPONENTS: dict[str, tuple[str, ...]] = {
    SETTINGS_PLUGIN: ("kv", "table", "button"),
    NAV_PAGE: ("kv", "table", "button", "progress", "text"),
    CARD_ACTIONS: ("button",),
    CARD_STATUS: ("badge", "text"),
    PRINT_FACTS: ("kv",),
    PRINT_SECTION: ("kv", "table", "button", "progress", "text"),
}

TONES = frozenset({"neutral", "info", "success", "warning", "danger"})
ICONS = frozenset({
    "activity", "bell", "bug", "camera", "check", "circle-alert", "clock", "cog",
    "droplet", "external-link", "file-text", "film", "flame", "folder-open", "gauge",
    "image", "info", "layers", "lightbulb", "link", "minus", "package", "pause",
    "play", "plug", "power", "refresh-cw", "search", "shield", "sliders-horizontal",
    "sparkles", "square", "thermometer", "timer", "trash-2", "triangle-alert", "upload",
    "video", "wind", "wrench", "zap",
})
WHEN_VALUES = frozenset({"any", "idle", "printing"})
#: Canonical printer states with a print in progress (paused/preparing included).
ACTIVE_STATES = frozenset({"printing", "preparing", "pausing", "paused", "stopping"})


def when_matches(when: str, printer_state: dict) -> bool:
    """Evaluate a card action's `when` against canonical printer state.

    Offline matches neither `idle` nor `printing`; `any` always matches."""
    if when == "any":
        return True
    connected = bool(printer_state.get("connected", True))
    if not connected:
        return False
    active = printer_state.get("state") in ACTIVE_STATES
    return active if when == "printing" else not active

MAX_COMPONENTS = 12
MAX_TEXT = 200
MAX_BADGE = 48
MAX_TEXT_SHORT = 40
MAX_LABEL = 24
MAX_LABEL_SECTION = 40
MAX_VALUE = 120
MAX_CONFIRM = 120
MAX_HREF = 500
MAX_KV_ROWS = 20
MAX_TABLE_COLUMNS = 8
MAX_TABLE_ROWS = 50
MAX_KEY = 128
MAX_CARD_ACTIONS = 16
MAX_ITEM_BYTES = 16 * 1024
_KEY_RE = re.compile(r"[^\x00-\x1f\x7f]{1,128}")
_ACTION_RE = signals.ACTION_RE


class UIError(ValueError):
    """A static or live UI item the core refuses, with a message a person can act on."""


@dataclass(frozen=True)
class NavPage:
    label: str
    permission: str
    icon: str | None = None


@dataclass(frozen=True)
class CardAction:
    action: str
    label: str
    permission: str
    icon: str | None = None
    confirm: str = ""
    when: str = "any"


@dataclass(frozen=True)
class UISpec:
    nav_page: NavPage | None = None
    card_actions: tuple[CardAction, ...] = ()


@dataclass(frozen=True)
class UIComponent:
    component: str
    data: dict


@dataclass(frozen=True)
class UIItem:
    permission: str
    components: tuple[UIComponent, ...]


def _only_keys(raw: dict, allowed: set[str], where: str) -> None:
    for key in raw:
        if key not in allowed:
            raise UIError(f"{where}: unknown key {key!r}")


def _plain_text(value, where: str, limit: int, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise UIError(f"{where} must be a string")
    text = value.strip()
    if not text:
        if required:
            raise UIError(f"{where} must not be empty")
        return ""
    if len(text) > limit:
        raise UIError(f"{where} is longer than {limit} characters")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in text):
        raise UIError(f"{where} contains control characters")
    return text


def _optional_text(value, where: str, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise UIError(f"{where} must be a string")
    if not value.strip():
        return None
    return _plain_text(value, where, limit)


def _permission(value, where: str) -> str:
    if not isinstance(value, str) or value not in users.PERMISSION_KEYS:
        raise UIError(
            f"{where}: unknown permission {value!r}; must be one of "
            f"{', '.join(users.PERMISSION_KEYS)}")
    return value


def _icon(value, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in ICONS:
        raise UIError(f"{where}: unknown icon {value!r}; must be one of "
                      f"{', '.join(sorted(ICONS))}")
    return value


def _tone(value, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in TONES:
        raise UIError(f"{where}: tone must be one of {', '.join(sorted(TONES))}")
    return value


def _href(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise UIError(f"{where} must be a non-empty string")
    href = value.strip()
    if len(href) > MAX_HREF:
        raise UIError(f"{where} is longer than {MAX_HREF} characters")
    if any(ord(ch) < 32 for ch in href):
        raise UIError(f"{where} contains control characters")
    if href.startswith("/") and not href.startswith("//"):
        return href
    parsed = urlsplit(href)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return href
    raise UIError(f"{where} must be an http(s) URL or an internal path")


def _number(value, where: str) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UIError(f"{where} must be a number")
    if not math.isfinite(value) or value < 0 or value > 100:
        raise UIError(f"{where} must be between 0 and 100")
    return value


def _kv_rows(value, where: str) -> list[dict]:
    if not isinstance(value, list):
        raise UIError(f"{where} must be a list of rows")
    if len(value) > MAX_KV_ROWS:
        raise UIError(f"{where}: at most {MAX_KV_ROWS} rows")
    rows = []
    for i, row in enumerate(value):
        rwhere = f"{where}[{i}]"
        if not isinstance(row, dict):
            raise UIError(f"{rwhere} must be a table")
        _only_keys(row, {"label", "value"}, rwhere)
        rows.append({
            "label": _plain_text(row.get("label"), f"{rwhere}.label", MAX_LABEL),
            "value": _plain_text(row.get("value"), f"{rwhere}.value", MAX_VALUE),
        })
    return rows


def _table_data(data: dict, where: str) -> dict:
    _only_keys(data, {"columns", "rows"}, where)
    columns = data.get("columns")
    if not isinstance(columns, list) or not columns:
        raise UIError(f"{where}.columns must be a non-empty list")
    if len(columns) > MAX_TABLE_COLUMNS:
        raise UIError(f"{where}.columns: at most {MAX_TABLE_COLUMNS} columns")
    clean_columns = [
        _plain_text(col, f"{where}.columns[{i}]", MAX_LABEL)
        for i, col in enumerate(columns)
    ]
    rows = data.get("rows")
    if not isinstance(rows, list):
        raise UIError(f"{where}.rows must be a list of rows")
    if len(rows) > MAX_TABLE_ROWS:
        raise UIError(f"{where}.rows: at most {MAX_TABLE_ROWS} rows")
    clean_rows = []
    for i, row in enumerate(rows):
        rwhere = f"{where}.rows[{i}]"
        if not isinstance(row, list):
            raise UIError(f"{rwhere} must be a list of cells")
        if len(row) != len(clean_columns):
            raise UIError(f"{rwhere} must have {len(clean_columns)} cells")
        clean_rows.append([
            _plain_text(cell, f"{rwhere}[{j}]", MAX_VALUE)
            for j, cell in enumerate(row)
        ])
    return {"columns": clean_columns, "rows": clean_rows}


def _component_data(name: str, data: dict, where: str) -> dict:
    if name in ("text", "badge"):
        allowed = {"text", "tone", "icon"}
        if name == "text":
            allowed.add("href")
        _only_keys(data, allowed, f"{where}.data")
        limit = MAX_TEXT if name == "text" else MAX_BADGE
        out: dict = {"text": _plain_text(data.get("text"), f"{where}.data.text", limit)}
        tone = _tone(data.get("tone"), f"{where}.data.tone")
        icon = _icon(data.get("icon"), f"{where}.data.icon")
        if tone is not None:
            out["tone"] = tone
        if icon is not None:
            out["icon"] = icon
        if name == "text" and data.get("href") is not None:
            out["href"] = _href(data.get("href"), f"{where}.data.href")
        return out
    if name == "kv":
        _only_keys(data, {"rows"}, f"{where}.data")
        return {"rows": _kv_rows(data.get("rows"), f"{where}.data.rows")}
    if name == "table":
        return _table_data(data, f"{where}.data")
    if name == "progress":
        _only_keys(data, {"percent", "label", "text"}, f"{where}.data")
        out = {"percent": _number(data.get("percent"), f"{where}.data.percent")}
        label = _optional_text(data.get("label"), f"{where}.data.label", MAX_LABEL_SECTION)
        text = _optional_text(data.get("text"), f"{where}.data.text", MAX_TEXT_SHORT)
        if label is not None:
            out["label"] = label
        if text is not None:
            out["text"] = text
        return out
    if name == "button":
        _only_keys(data, {"label", "action", "icon", "confirm"}, f"{where}.data")
        action = data.get("action")
        if not isinstance(action, str) or not _ACTION_RE.fullmatch(action):
            raise UIError(f"{where}.data.action is not a valid action name")
        out = {
            "label": _plain_text(data.get("label"), f"{where}.data.label", MAX_LABEL),
            "action": action,
        }
        icon = _icon(data.get("icon"), f"{where}.data.icon")
        if icon is not None:
            out["icon"] = icon
        confirm = _optional_text(data.get("confirm"), f"{where}.data.confirm", MAX_CONFIRM)
        if confirm is not None:
            out["confirm"] = confirm
        return out
    raise UIError(f"{where}: unknown component {name!r}")


def validate_component(raw, slot: str, where: str) -> UIComponent:
    if not isinstance(raw, dict):
        raise UIError(f"{where} must be a table")
    _only_keys(raw, {"component", "data"}, where)
    name = raw.get("component")
    if not isinstance(name, str) or name not in SLOT_COMPONENTS[slot]:
        raise UIError(
            f"{where}: component must be one of {', '.join(SLOT_COMPONENTS[slot])} for {slot}")
    data = raw.get("data")
    if not isinstance(data, dict):
        raise UIError(f"{where}.data must be a table")
    return UIComponent(name, _component_data(name, data, where))


def validate_components(raw, slot: str, where: str) -> tuple[UIComponent, ...]:
    if not isinstance(raw, list) or not raw:
        raise UIError(f"{where}: components must be a non-empty list")
    if len(raw) > MAX_COMPONENTS:
        raise UIError(f"{where}: at most {MAX_COMPONENTS} components")
    components = tuple(
        validate_component(entry, slot, f"{where}.components[{i}]")
        for i, entry in enumerate(raw)
    )
    if slot == CARD_STATUS and len(components) != 1:
        raise UIError(f"{where}: {slot} takes exactly one component")
    if slot == PRINT_FACTS and len(components) != 1:
        raise UIError(f"{where}: {slot} takes exactly one kv component")
    return components


def validate_live_item(slot: str, item, *, taken_actions: set[str] | frozenset[str] = frozenset(),
                       required_permission: str | None = None) -> UIItem:
    if slot not in LIVE_SLOTS:
        if slot in SLOTS:
            raise UIError(f"{slot} only accepts static entries in the manifest")
        raise UIError(f"unknown UI slot {slot!r}")
    if not isinstance(item, dict):
        raise UIError("a UI item must be a dict")
    _only_keys(item, {"permission", "components"}, "UI item")
    permission = _permission(item.get("permission"), "UI item")
    if required_permission is not None and permission != required_permission:
        raise UIError(
            f"UI item: {slot} permission must match the manifest ({required_permission!r})")
    components = validate_components(item.get("components"), slot, "UI item")
    seen_actions: set[str] = set()
    for component in components:
        if component.component != "button":
            continue
        action = component.data["action"]
        if action in taken_actions:
            raise UIError(
                f"button action {action!r} clashes with a declared action")
        if action in seen_actions:
            raise UIError(f"button action {action!r} appears twice in one item")
        seen_actions.add(action)
    return UIItem(permission, components)


def validate_key(slot: str, key) -> str:
    if slot not in SLOTS:
        raise UIError(f"unknown UI slot {slot!r}")
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise UIError("a UI key must be a non-empty string without control characters")
    if len(key) > MAX_KEY:
        raise UIError(f"a UI key is longer than {MAX_KEY} characters")
    if SLOT_CONTEXT[slot] == "main" and key != "main":
        raise UIError(f"{slot} uses the fixed key 'main'")
    return key


def parse_manifest_ui(raw, settings_action_keys: set[str], directory: Path) -> UISpec:
    """Validate the manifest's ``[[ui]]`` entries (static items only)."""
    if not isinstance(raw, list):
        raise UIError(f"{directory}: ui must be a list of tables")
    nav: NavPage | None = None
    actions: list[CardAction] = []
    seen_actions: set[str] = set()
    where = f"{directory} [[ui]]"
    for i, entry in enumerate(raw):
        ewhere = f"{where}[{i}]"
        if not isinstance(entry, dict):
            raise UIError(f"{ewhere} must be a table")
        slot = entry.get("slot")
        if slot == NAV_PAGE:
            _only_keys(entry, {"slot", "label", "icon", "permission"}, ewhere)
            if nav is not None:
                raise UIError(f"{ewhere}: a plugin can declare only one nav.page")
            label = _plain_text(entry.get("label"), f"{ewhere}.label", MAX_LABEL)
            icon = _icon(entry.get("icon"), f"{ewhere}.icon")
            permission = _permission(entry.get("permission"), f"{ewhere}.permission")
            nav = NavPage(label=label, permission=permission, icon=icon)
        elif slot == CARD_ACTIONS:
            _only_keys(entry, {
                "slot", "action", "label", "icon", "confirm", "when", "permission",
            }, ewhere)
            action = entry.get("action")
            if not isinstance(action, str) or not action.strip():
                raise UIError(f"{ewhere}.action must be a non-empty string")
            action = action.strip()
            if not _ACTION_RE.fullmatch(action):
                raise UIError(f"{ewhere}.action is not a valid action name")
            if action in settings_action_keys:
                raise UIError(f"{ewhere}.action {action!r} clashes with a settings action")
            if action in seen_actions:
                raise UIError(f"{ewhere}: duplicate action {action!r}")
            seen_actions.add(action)
            label = _plain_text(entry.get("label"), f"{ewhere}.label", MAX_LABEL)
            icon = _icon(entry.get("icon"), f"{ewhere}.icon")
            confirm = _optional_text(entry.get("confirm"), f"{ewhere}.confirm", MAX_CONFIRM)
            when = entry.get("when", "any")
            if not isinstance(when, str) or when not in WHEN_VALUES:
                raise UIError(f"{ewhere}.when must be one of {', '.join(sorted(WHEN_VALUES))}")
            permission = _permission(entry.get("permission"), f"{ewhere}.permission")
            actions.append(CardAction(
                action=action, label=label, permission=permission, icon=icon,
                confirm=confirm or "", when=when))
            if len(actions) > MAX_CARD_ACTIONS:
                raise UIError(f"{where}: at most {MAX_CARD_ACTIONS} card actions")
        elif slot is None:
            raise UIError(f"{ewhere}: slot is required")
        elif slot in SLOTS:
            raise UIError(f"{ewhere}: {slot} has no static manifest entry")
        else:
            raise UIError(f"{ewhere}: unknown UI slot {slot!r}")
    return UISpec(nav_page=nav, card_actions=tuple(actions))


class UIRegistry:
    """The live UI items one host keeps in memory, per (plugin, slot, key)."""

    def __init__(self):
        self._lock = threading.RLock()
        self._items: dict[tuple[str, str, str], UIItem] = {}

    def set(self, plugin_id: str, slot: str, key: str, item,
            *, taken_actions: set[str] | frozenset[str] = frozenset(),
            required_permission: str | None = None) -> bool:
        key = validate_key(slot, key)
        normalized = validate_live_item(
            slot, item, taken_actions=taken_actions, required_permission=required_permission)
        with self._lock:
            new_actions = {c.data["action"] for c in normalized.components
                           if c.component == "button"}
            if new_actions:
                for (pid, old_slot, old_key), existing in self._items.items():
                    if pid != plugin_id or (old_slot, old_key) == (slot, key):
                        continue
                    if not (slot in (NAV_PAGE, SETTINGS_PLUGIN)
                            and old_slot in (NAV_PAGE, SETTINGS_PLUGIN)):
                        continue
                    existing_actions = {c.data["action"] for c in existing.components
                                        if c.component == "button"}
                    clash = new_actions & existing_actions
                    if clash:
                        raise UIError(
                            f"button action {sorted(clash)[0]!r} is already used by "
                            f"{old_slot} ({old_key!r})")
            old = self._items.get((plugin_id, slot, key))
            if old == normalized:
                return False
            self._items[(plugin_id, slot, key)] = normalized
            return True

    def clear(self, plugin_id: str, slot: str, key: str) -> bool:
        key = validate_key(slot, key)
        if slot not in LIVE_SLOTS:
            raise UIError(f"{slot} only accepts static entries in the manifest")
        with self._lock:
            return self._items.pop((plugin_id, slot, key), None) is not None

    def clear_plugin(self, plugin_id: str) -> bool:
        with self._lock:
            keys = [k for k in self._items if k[0] == plugin_id]
            for k in keys:
                del self._items[k]
            return bool(keys)

    def clear_all(self) -> None:
        with self._lock:
            self._items.clear()

    def items(self) -> list[tuple[str, str, str, UIItem]]:
        with self._lock:
            return [(pid, slot, key, item) for (pid, slot, key), item in self._items.items()]

    def items_for(self, plugin_id: str) -> list[tuple[str, str, UIItem]]:
        with self._lock:
            return [(slot, key, item) for (pid, slot, key), item in self._items.items()
                    if pid == plugin_id]
