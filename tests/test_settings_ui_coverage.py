"""Every feature and config field that exists server-side must be reachable in the UI.

The Features page renders groups from a fixed key list (web/src/routes/settings/features),
the Integrations page from GROUPS (…/integrations), and the notification channels from
CHANNELS (…/notifications). A feature or config field that no list claims simply never shows
up, which bit us twice in practice (the bridge config, then the bridge's own feature flag).
These tests pin the coupling.
"""
import re
from pathlib import Path

import config
import features

_SETTINGS = Path(__file__).parent.parent / "web" / "src" / "routes" / "settings"

# Features managed elsewhere in the UI, deliberately not on the Features page:
# external_api lives on the API-keys page; file_upload and report_problem are
# preconditions consumed by other features.
_NOT_ON_FEATURES_PAGE = {"external_api", "file_upload", "report_problem"}

# Config-field prefixes managed on their own pages, not the Integrations page:
# the notification channels on Notifications, the backup interval on Backup,
# the advanced-control log on the printer controls, the plugin notification
# ceiling on Notifications.
_NOT_INTEGRATIONS_PREFIXES = {"ntfy.", "telegram.", "discord.", "webhook.", "backup.", "control.",
                              "notify."}


def _page(name: str) -> str:
    return (_SETTINGS / name / "+page.svelte").read_text()


def _block(source: str, const_name: str) -> str:
    start = source.index(f"const {const_name}")
    return source[start:source.index("];", start)]


def test_every_feature_is_listed_on_the_features_page():
    listed = set(re.findall(r"'([a-z_0-9]+)'", _block(_page("features"), "GROUPS")))
    missing = [k for k in features.FEATURES
               if k not in listed and k not in _NOT_ON_FEATURES_PAGE
               and not k.startswith("notify_")]   # channels: pinned separately
    assert not missing, (
        f"features with no row on the Features page: {missing}. Add them to GROUPS in "
        f"web/src/routes/settings/features/+page.svelte or to the allowlist here")


def test_every_notification_feature_is_a_channel_on_the_notifications_page():
    channels = set(re.findall(r"feature: '([a-z_0-9]+)'", _block(_page("notifications"), "CHANNELS")))
    missing = [k for k in features.FEATURES if k.startswith("notify_") and k not in channels]
    assert not missing, (
        f"notification features with no channel row on the Notifications page: {missing}. "
        f"Add them to CHANNELS in web/src/routes/settings/notifications/+page.svelte")


def test_every_config_field_has_an_integrations_group():
    claimed = set(re.findall(r"prefix: '([a-z_0-9]+\.)'", _block(_page("integrations"), "GROUPS")))
    claimed |= set(re.findall(r"prefix: '([a-z_0-9]+\.)'", _block(_page("notifications"), "CHANNELS")))
    unclaimed = sorted({k.split(".", 1)[0] + "." for k in config.FIELDS} - claimed - _NOT_INTEGRATIONS_PREFIXES)
    assert not unclaimed, (
        f"config field prefixes belonging to no settings page: {unclaimed}. Add a prefix group "
        f"in GROUPS (integrations) or CHANNELS (notifications), or to the allowlist here")


# ── Config field TYPES must reach an operable control ────────────────────────
# Reachability alone does not catch a type the renderer never learned: a channel renderer
# once shipped type-blind, so a bool showed as a textbox saying "true" (fixed in #84).
# These two renderers are where the server's field types flow into controls.

_TEXT_TYPES = {"url", "text", "path"}                  # plain text input on purpose
# The control each type must reach, as the renderers write it (`f.type === 'secret' ? 'password' : ...`).
_BRANCHED_TYPES = {"bool": r"type === 'bool'\)?\s*\{?", "int": r"type === 'int' \? 'number'", "secret": r"type === 'secret' \? 'password'"}


def test_every_config_field_type_has_a_control_branch():
    declared = {f.type for f in config.FIELDS.values()}
    unknown = declared - _TEXT_TYPES - set(_BRANCHED_TYPES)
    assert not unknown, (
        f"new config field type(s) {unknown}: give the renderers a control branch (and add the "
        f"type to _BRANCHED_TYPES), or declare it text-on-purpose in _TEXT_TYPES")
    for name in ("integrations", "notifications"):
        source = _page(name)
        for typ, pattern in _BRANCHED_TYPES.items():
            assert re.search(pattern, source), (
                f"settings/{name}: the field renderer has no working `{typ}` branch "
                f"(expected `{pattern}`); a {typ} field would show as the wrong control")
