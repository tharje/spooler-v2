#!/usr/bin/env python3
"""Build (and optionally write) an Elegoo Canvas NTAG213 tag from a Spoolman spool.

The Canvas reads a 96-byte filament block at tag offset 0x40 (page 16).  This
script fetches one spool from Spoolman, maps its material to an Elegoo material
and subtype code, writes the exact RGB colour, the nozzle range, diameter and
nominal weight, and prints the A2 page-write commands for a phone NFC app.
With --write it uses nfcpy and a USB reader, then reads the pages back and, with
--link, links the tag UID to the spool in Spoolman.

Nothing here is Elegoo-proprietary except the format itself; the layout is the
community-verified one used by ELG-RFID and Savion's editor.

Examples
--------
    # dry run: show what would be written and the A2 commands
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 --spool-id 12

    # dry run without Spoolman (a saved GET /api/v1/spool/<id> JSON)
    python3 scripts/spoolman_elegoo_tag.py --from-json spool-12.json --no-files

    # only the commands, ready to pipe into pbcopy
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 \
        --spool-id 12 --plain --a2-oneline | pbcopy

    # every spool: one ready-to-paste A2 file and one .bin per spool
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 \
        --all --out-dir ~/Desktop/elegoo-tags

    # write with an ACR122U/PN532, verify, and link the UID in Spoolman
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 \
        --spool-id 12 --write --link

    # put a Spoolman URL in the free NDEF area as well; --url-base defaults to
    # --spoolman, but the phone may need a different address
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman:7912 \
        --spool-id 12 --url-base https://spool.example.com --write --link

    # stock Elegoo tag: write only the NDEF URL and keep the factory block
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 \
        --spool-id 12 --url-only

    # interactive: newest spools first, A2 commands go to the clipboard
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 \
        --interactive

Requires Python 3.10+ and only the standard library for the dry run.  --write
needs nfcpy and a supported reader (ACR122U, PN532, RC-S380, ...):

    venv/bin/pip install nfcpy

Pages 0-3 (UID, BCC, lock bytes, capability container) and pages 40-44 (NTAG
configuration) are never written.  Use an NTAG213 (native), NTAG215 or NTAG216.
--url-only writes only pages 4-15, so a stock Elegoo tag keeps its factory
filament block on pages 16-39.

--url-base defaults to --spoolman.  Set it when the phone reaches Spoolman at
another address (an external hostname, or a LAN address while --spoolman is
localhost).  A loopback --spoolman is refused when --url-base is omitted,
because the tag would only work on this machine.

--interactive needs two Spoolman spool extra fields: has_nfc_tag (Boolean) and,
optionally, nfc_tag_source (Choice factory/written) and nfc_tag_written_at
(Text).  Add them under Settings -> Extra Fields -> Spools.  Writing a tag
copies the A2 commands to the clipboard, ready for NFC Tools on a phone; it
asks before marking the spool in Spoolman.  A spool whose filament already has
a tagged spool is skipped: use m to move that tag to the replacement.

The Elegoo profile is matched from Spoolman's material and name.  For an exact
match, add a per-filament (or per-spool) extra field:
    elegoo_subtype  Text/Choice   PLA BASIC, RAPID PETG, ...
    elegoo_min_temp / elegoo_max_temp  Integer
The base material comes from Spoolman's material; elegoo_subtype only names the
vendor profile.  When an Elegoo spool's name is ambiguous (for example
"PLA Green"), --interactive asks for the subtype and offers to save it on the
filament; --all reports the spool instead of guessing.  --material/--subtype
are one-off overrides.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlparse

# 180 bytes: a known-good Elegoo/NDEF tag image.  Only 0x10-0x9F are written.
# Pages 0-3 in this template are placeholders; the real tag keeps its own UID.
TEMPLATE = bytes.fromhex(
    "5344E57A01A00004A5480000E1101200"
    "0103A00C34030FD1010B5502656C6567"
    "6F6F2E636F6DFE000000000000000000"
    "00000000000000000000000000000000"
    "36EEEEEEEE0000000080766500000000"
    "000000FF00BE00E60000000000AF03E8"
    "2501C800000000000000000000000000"
    "00000000000000000000000000000000"
    "00000000000000000000000000000000"
    "00000000000000000000000000000000"
    "00000000000000000000000000000000"
    "BD040000"
)

# Pages 4-15 hold the lock-control TLV and the free NDEF area.  16-39 are the
# Elegoo filament block, which a stock Elegoo tag already carries.
NDEF_PAGES = range(4, 16)
FULL_PAGES = range(4, 40)

# Spoolman spool extra fields.  has_nfc_tag is required; the other two are used
# when they are defined (Spoolman refuses unknown extra fields).
TAG_FIELD = "has_nfc_tag"
TAG_SOURCE_FIELD = "nfc_tag_source"
TAG_WRITTEN_AT_FIELD = "nfc_tag_written_at"
TAG_SOURCE_FACTORY = "factory"
TAG_SOURCE_WRITTEN = "written"

# Elegoo material codes (32-bit, big-endian).
MATERIAL_CODES = {
    "PLA": 0x00807665,
    "PETG": 0x80698471,
    "ABS": 0x00656683,
    "TPU": 0x00848085,
    "PA": 0x00008065,
    "CPE": 0x00678069,
    "PC": 0x00008067,
    "PVA": 0x00808665,
    "ASA": 0x00658365,
    "BVOH": 0x42564F48,
    "EVA": 0x00455641,
    "HIPS": 0x48495053,
    "PP": 0x00005050,
    "PPA": 0x00505041,
    "PPS": 0x00505053,
}

# Elegoo material/subtype codes (16-bit, big-endian): the family byte selects
# the base material, the low byte the variant.  PLA is family 0x00, PETG 0x01...
SUBTYPE_CODES = {
    "PLA": 0x0000,
    "PLA+": 0x0001,
    "PLA PRO": 0x0002,
    "PLA SILK": 0x0003,
    "PLA-CF": 0x0004,
    "PLA CARBON": 0x0005,
    "PLA MATTE": 0x0006,
    "PLA FLUO": 0x0007,
    "PLA WOOD": 0x0008,
    "PLA BASIC": 0x0009,
    "RAPID PLA+": 0x000A,
    "PLA MARBLE": 0x000B,
    "PLA GALAXY": 0x000C,
    "PLA RED COPPER": 0x000D,
    "PLA SPARKLE": 0x000E,
    "PETG": 0x0100,
    "PETG-CF": 0x0101,
    "PETG-GF": 0x0102,
    "PETG PRO": 0x0103,
    "PETG TRANSLUCENT": 0x0104,
    "RAPID PETG": 0x0105,
    "ABS": 0x0200,
    "ABS-GF": 0x0201,
    "TPU": 0x0300,
    "TPU 95A": 0x0301,
    "RAPID TPU 95A": 0x0302,
    "PA": 0x0400,
    "PA-CF": 0x0401,
    "PAHT-CF": 0x0403,
    "PA6": 0x0404,
    "PA6-CF": 0x0405,
    "PA12": 0x0406,
    "PA12-CF": 0x0407,
    "CPE": 0x0500,
    "PC": 0x0600,
    "PCTG": 0x0601,
    "PC-FR": 0x0602,
    "PVA": 0x0700,
    "ASA": 0x0800,
    "BVOH": 0x0900,
    "EVA": 0x0A00,
    "HIPS": 0x0B00,
    "PP": 0x0C00,
    "PP-CF": 0x0C01,
    "PP-GF": 0x0C02,
    "PPA": 0x0D00,
    "PPA-CF": 0x0D01,
    "PPA-GF": 0x0D02,
    "PPS": 0x0E00,
    "PPS-CF": 0x0E02,
}

# Used when Spoolman has no settings_extruder_temp and no explicit extra fields.
DEFAULT_TEMPS = {
    "PLA": (190, 230),
    "PETG": (230, 260),
    "ABS": (240, 270),
    "ASA": (240, 270),
    "TPU": (210, 240),
    "PA": (250, 280),
    "PC": (260, 300),
    "PVA": (190, 220),
    "CPE": (240, 260),
    "BVOH": (190, 220),
    "EVA": (200, 230),
    "HIPS": (230, 250),
    "PP": (220, 250),
    "PPA": (260, 300),
    "PPS": (300, 340),
}

MATERIAL_FAMILIES = {
    "PLA": 0x00, "PETG": 0x01, "ABS": 0x02, "TPU": 0x03, "PA": 0x04,
    "CPE": 0x05, "PC": 0x06, "PVA": 0x07, "ASA": 0x08, "BVOH": 0x09,
    "EVA": 0x0A, "HIPS": 0x0B, "PP": 0x0C, "PPA": 0x0D, "PPS": 0x0E,
}
BASE_MATERIALS = tuple(sorted(MATERIAL_CODES, key=len, reverse=True))
SUBTYPE_WORDS = {
    name: tuple(word for word in re.split(r"[\s-]+", name) if word)
    for name in SUBTYPE_CODES
}
SUBTYPES_LONGEST_FIRST = tuple(
    sorted(SUBTYPE_CODES, key=lambda name: (len(SUBTYPE_WORDS[name]), len(name)), reverse=True)
)
# Marketing words that should not turn "Basic Texture Grey" into Elegoo
# "PLA Basic" unless the product actually says "PLA Basic" contiguously.
GENERIC_SUBTYPE_WORDS = {"BASIC", "PRO", "PLUS"}


def _has_word(text: str, word: str) -> bool:
    """Word match that also handles '+': PETG RAPID matches RAPID PETG."""
    return bool(re.search(rf"(?<![A-Z0-9]){re.escape(word)}(?![A-Z0-9])", text))


class TagError(Exception):
    """A clear, user-facing reason the tag cannot be built or written."""


class Profile(NamedTuple):
    """The resolved Elegoo profile and where it came from."""

    base: str
    subtype: str
    material_code: int
    subtype_code: int
    source: str  # cli, extra, name, base, ambiguous
    ambiguous: bool = False


class AmbiguousProfile(TagError):
    """The data does not say which Elegoo subtype this spool is."""

    def __init__(self, spool: dict, profile: Profile):
        filament = spool.get("filament") or {}
        name = " ".join(
            str(part) for part in (
                (filament.get("vendor") or {}).get("name"),
                filament.get("material"),
                filament.get("name"),
            ) if part
        ) or "(unnamed filament)"
        suggestion = "PLA BASIC" if profile.base == "PLA" else profile.base
        known = ", ".join(sorted(subtypes_for(profile.base)))
        super().__init__(
            f"Spool {int(spool.get('id') or 0)} ({name}) has no Elegoo subtype "
            f"in Spoolman. Set elegoo_subtype on its filament (for example "
            f"{suggestion!r}) or pass --subtype. Known {profile.base} subtypes: {known}."
        )


def subtypes_for(base: str) -> list[str]:
    family = MATERIAL_FAMILIES[base]
    return [name for name, code in SUBTYPE_CODES.items() if code >> 8 == family]


def colours_enabled(stream=None) -> bool:
    """ANSI colours only on a terminal, and never when NO_COLOR is set."""
    stream = stream or sys.stdout
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    force = os.environ.get("FORCE_COLOR")
    if force is not None:
        return force.strip().lower() not in ("0", "false", "no", "off")
    return bool(getattr(stream, "isatty", lambda: False)())


def colour_marker(rgb: tuple[int, int, int] | None, *, text: str | None = None,
                  colors: bool = False) -> str:
    """A #RRGGBB label, optionally on a truecolour swatch of that exact RGB."""
    if rgb is None:
        return text or ""
    r, g, b = rgb
    label = text or f"#{r:02X}{g:02X}{b:02X}"
    if not colors:
        return label
    # Black text on a light swatch, white on a dark one.
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    foreground = "0;0;0" if luma >= 140 else "255;255;255"
    return f"\x1b[48;2;{r};{g};{b}m\x1b[38;2;{foreground}m {label} \x1b[0m"


def spool_colour(spool: dict) -> tuple[int, int, int] | None:
    """The spool's exact RGB, or None when Spoolman has no usable colour."""
    try:
        return parse_color(spool.get("filament") or {})
    except TagError:
        return None


def is_loopback_url(url: str) -> bool:
    """True when a phone could not reach this URL on the LAN."""
    host = (urlparse(url).hostname or "").lower()
    return (
        host in {"localhost", "0.0.0.0", "::", "::1"}
        or host.endswith(".localhost")
        or host.startswith("127.")
    )


def phone_url_base(args) -> str:
    """The address a phone tap should use: --url-base, else --spoolman.

    --spoolman can be an internal address (localhost, a Docker service name);
    --url-base is the address the phone actually reaches.  When only one is
    given, the other modes use it, but a loopback address is refused because a
    tag pointing at localhost is useless on a phone.
    """
    if args.url_base:
        return args.url_base.rstrip("/")
    base = (args.spoolman or "").rstrip("/")
    if not base:
        raise TagError(
            "Pass --spoolman (or --url-base) so the tag can link to the spool"
        )
    if is_loopback_url(base):
        raise TagError(
            f"{base!r} is only reachable on this machine, so a phone tap would "
            "fail. Pass --url-base with the address the phone uses, for example "
            "--url-base http://192.0.2.10:7912"
        )
    return base


def normalize_text(*parts: object) -> str:
    text = " ".join(str(p) for p in parts if p)
    return re.sub(r"\s+", " ", text.upper()).strip()


def pick_material(spool: dict) -> tuple[str, str, int, int]:
    """Return (base material, subtype name, material code, subtype code)."""
    filament = spool.get("filament") or {}
    material_text = normalize_text(filament.get("material"))
    name_text = normalize_text(filament.get("name"))
    text = f"{material_text} {name_text}".strip()

    # Word-order-insensitive subtype match: "PETG + RAPID Black" still finds
    # "RAPID PETG", and "PLA Matte White" finds "PLA MATTE".  Longest/most
    # specific name wins, so "PLA MATTE" beats plain "PLA".  A generic word
    # ("Basic", "Pro", "Plus") only promotes the spool when the exact Elegoo
    # name appears inside one field, not across "PLA" + "Basic Texture".
    def matches(subtype: str) -> bool:
        words = SUBTYPE_WORDS[subtype]
        if (any(word in GENERIC_SUBTYPE_WORDS for word in words)
                and subtype not in material_text and subtype not in name_text):
            return False
        return all(_has_word(text, word) for word in words)

    base = next(
        (m for m in BASE_MATERIALS
         if re.search(rf"(?<![A-Z0-9]){re.escape(m)}(?![A-Z0-9])", text)),
        None,
    )
    if base is not None:
        family = MATERIAL_FAMILIES[base]
        subtype = next(
            (s for s in SUBTYPES_LONGEST_FIRST
             if SUBTYPE_CODES[s] >> 8 == family and matches(s)),
            base,
        )
        return base, subtype, MATERIAL_CODES[base], SUBTYPE_CODES[subtype]

    # Base may be implied only by a subtype ("PAHT-CF", "PCTG").
    subtype = next((s for s in SUBTYPES_LONGEST_FIRST if matches(s)), None)
    if subtype is not None:
        family = SUBTYPE_CODES[subtype] >> 8
        base = next((m for m, f in MATERIAL_FAMILIES.items() if f == family), None)
        if base is not None:
            return base, subtype, MATERIAL_CODES[base], SUBTYPE_CODES[subtype]

    supported = ", ".join(sorted(MATERIAL_CODES))
    raise TagError(
        f"Spoolman material {filament.get('material')!r} / name {filament.get('name')!r} "
        f"has no Elegoo base material. Supported: {supported}. "
        "Set the Spoolman material to the base polymer (PLA, PETG, ABS, ...) "
        "or pass --material/--subtype explicitly."
    )


def pick_subtype(base: str, subtype: str | None) -> tuple[str, int]:
    if subtype:
        key = normalize_text(subtype)
        if key not in SUBTYPE_CODES:
            raise TagError(
                f"Unknown Elegoo subtype {subtype!r}. Known: "
                + ", ".join(sorted(SUBTYPE_CODES))
            )
        if SUBTYPE_CODES[key] >> 8 != MATERIAL_FAMILIES[base]:
            raise TagError(f"Subtype {key!r} does not belong to material {base!r}")
        return key, SUBTYPE_CODES[key]
    return base, SUBTYPE_CODES[base]


def _validate_material(value: str) -> str:
    key = normalize_text(value)
    if key not in MATERIAL_CODES:
        raise TagError(
            f"Unknown Elegoo material {value!r}. Known: "
            + ", ".join(sorted(MATERIAL_CODES))
        )
    return key


def _family_has_other_subtypes(base: str) -> bool:
    family = MATERIAL_FAMILIES[base]
    return any(
        code >> 8 == family and name != base
        for name, code in SUBTYPE_CODES.items()
    )


def resolve_profile(spool: dict, material: str | None = None,
                    subtype: str | None = None) -> Profile:
    """Resolve the Elegoo profile: CLI, filament extra, then name matching.

    ``elegoo_subtype`` is the only vendor-specific field; the base material
    comes from Spoolman.  A base-only match for an Elegoo spool is marked
    ambiguous so the caller can ask instead of guessing.
    """
    filament = spool.get("filament") or {}
    if material or subtype:
        if material:
            base = _validate_material(material)
            mat_code = MATERIAL_CODES[base]
        else:
            base, _picked, mat_code, _sub_code = pick_material(spool)
        picked, sub_code = pick_subtype(base, subtype)
        return Profile(base, picked, mat_code, sub_code, "cli")

    explicit_subtype = extra_text(spool, "elegoo_subtype")
    if explicit_subtype:
        key = normalize_text(explicit_subtype)
        if key not in SUBTYPE_CODES:
            raise TagError(
                f"Unknown Elegoo subtype {explicit_subtype!r} in elegoo_subtype. "
                "Known: " + ", ".join(sorted(SUBTYPE_CODES))
            )
        family = SUBTYPE_CODES[key] >> 8
        try:
            base, _picked, mat_code, _sub_code = pick_material(spool)
        except TagError:
            base = next(
                (name for name, value in MATERIAL_FAMILIES.items() if value == family),
                None,
            )
            if base is None:
                raise
            mat_code = MATERIAL_CODES[base]
        picked, sub_code = pick_subtype(base, key)
        return Profile(base, picked, mat_code, sub_code, "extra")

    base, picked, mat_code, sub_code = pick_material(spool)
    vendor = normalize_text((filament.get("vendor") or {}).get("name"))
    ambiguous = (
        _has_word(vendor, "ELEGOO")
        and picked == base
        and _family_has_other_subtypes(base)
    )
    source = "base" if picked == base else "name"
    return Profile(base, picked, mat_code, sub_code, source, ambiguous)


def url_only_profile(profile: Profile) -> Profile:
    """A placeholder block for --url-only: pages 16-39 are not written."""
    return Profile(
        profile.base, profile.base, profile.material_code,
        SUBTYPE_CODES[profile.base], "url-only",
    )


def parse_color(filament: dict) -> tuple[int, int, int]:
    raw = filament.get("color_hex")
    if not raw:
        multi = filament.get("multi_color_hexes")
        if isinstance(multi, str):
            multi = multi.split(",")[0]
        elif isinstance(multi, list) and multi:
            multi = multi[0]
        raw = multi
    if not raw:
        raise TagError(
            "Spoolman has no colour for this filament.  The colour is the identity "
            "key; set filament.color_hex (e.g. 1A1A1A) and try again."
        )
    value = str(raw).strip().lstrip("#")
    if len(value) == 8:
        value = value[:6]
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
        raise TagError(f"Spoolman colour {raw!r} is not a 6-digit RGB hex value")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def extra_number(extra: object, *keys: str) -> float | None:
    if not isinstance(extra, dict):
        return None
    for key in keys:
        raw = extra.get(key)
        if raw in (None, ""):
            continue
        try:
            return float(decode_extra(raw))
        except (TypeError, ValueError):
            continue
    return None


def pick_temps(spool: dict, base: str) -> tuple[int, int]:
    filament = spool.get("filament") or {}
    for extra in (spool.get("extra"), filament.get("extra")):
        low = extra_number(extra, "elegoo_min_temp", "min_temp", "nozzle_min")
        high = extra_number(extra, "elegoo_max_temp", "max_temp", "nozzle_max")
        if low is not None and high is not None:
            return int(low), int(high)

    default_low, default_high = DEFAULT_TEMPS[base]
    setting = filament.get("settings_extruder_temp")
    try:
        center = float(setting) if setting not in (None, "") else None
    except (TypeError, ValueError):
        center = None
    if center is None:
        return default_low, default_high
    return max(120, int(center) - 10), min(350, int(center) + 10)


def pick_weight(spool: dict) -> int:
    filament = spool.get("filament") or {}
    weight = filament.get("weight")
    if weight:
        return max(1, min(65535, round(float(weight))))

    initial = spool.get("initial_weight")
    tare = filament.get("spool_weight")
    if initial and tare:
        return max(1, min(65535, round(float(initial) - float(tare))))
    return 1000


def pick_diameter(spool: dict) -> int:
    filament = spool.get("filament") or {}
    try:
        mm = float(filament.get("diameter") or 1.75)
    except (TypeError, ValueError):
        mm = 1.75
    return max(1, min(65535, round(mm * 100)))


def bcd(value: int) -> int:
    return ((value // 10) << 4) | (value % 10)


def ndef_uri(url: str) -> bytes:
    """A single NDEF URI record, placed after the lock-control TLV at 0x15.

    The free area is 0x15-0x3F (43 bytes).  TLV (3) + record header (5) leaves
    35 bytes for the URL after the scheme prefix.
    """
    prefix = 0x00
    rest = url
    if url.startswith("https://"):
        prefix, rest = 0x04, url[len("https://") :]
    elif url.startswith("http://"):
        prefix, rest = 0x03, url[len("http://") :]
    payload = bytes([prefix]) + rest.encode("ascii")
    record = bytes([0xD1, 0x01, len(payload), 0x55]) + payload
    tlv = bytes([0x03, len(record)]) + record + b"\xFE"
    if len(tlv) > 0x2B:  # 0x15 + 0x2B == 0x40
        raise TagError(
            f"URL {url!r} is too long for the free NDEF area "
            f"({len(rest)} bytes after the scheme, max 35). "
            "Use a short host/path, or omit --url-base."
        )
    return tlv


def build_image(
    spool: dict,
    *,
    url: str | None = None,
    material: str | None = None,
    subtype: str | None = None,
    when: date | None = None,
    profile: Profile | None = None,
) -> bytes:
    """Return the 180-byte tag image for a Spoolman spool dict."""
    filament = spool.get("filament") or {}
    profile = profile or resolve_profile(spool, material, subtype)
    if profile.ambiguous:
        raise AmbiguousProfile(spool, profile)
    base, mat_code, sub_code = profile.base, profile.material_code, profile.subtype_code

    r, g, b = parse_color(filament)
    low, high = pick_temps(spool, base)
    weight = pick_weight(spool)
    diameter = pick_diameter(spool)
    today = when or date.today()

    image = bytearray(TEMPLATE)
    # Filament block (0x40-0x9F).
    image[0x40] = 0x36
    image[0x41:0x45] = b"\xEE\xEE\xEE\xEE"
    image[0x45:0x47] = b"\x00\x00"                 # product/filament code
    image[0x48:0x4C] = mat_code.to_bytes(4, "big")
    image[0x4C:0x4E] = sub_code.to_bytes(2, "big")
    image[0x4E:0x50] = b"\x00\x00"
    image[0x50:0x53] = bytes([r, g, b])
    image[0x53] = 0xFF                              # no finish modifier
    image[0x54:0x56] = low.to_bytes(2, "big")
    image[0x56:0x58] = high.to_bytes(2, "big")
    image[0x58:0x5C] = b"\x00\x00\x00\x00"
    image[0x5C:0x5E] = diameter.to_bytes(2, "big")
    image[0x5E:0x60] = weight.to_bytes(2, "big")
    image[0x60] = bcd(today.year % 100)
    image[0x61] = bcd(today.month)

    # NDEF area: preserve the lock-control TLV at 0x10-0x14; replace 0x15-0x3F.
    image[0x15:0x40] = b"\x00" * (0x40 - 0x15)
    if url:
        image[0x15 : 0x15 + len(ndef_uri(url))] = ndef_uri(url)
    else:
        image[0x15:0x18] = b"\x03\x00\xFE"          # empty NDEF message
    return bytes(image)


def a2_commands(image: bytes, *, url_only: bool = False) -> list[str]:
    """One A2 page-write command per page 4..15 (URL only) or 4..39 (full tag)."""
    pages = NDEF_PAGES if url_only else FULL_PAGES
    return [
        f"A2:{page:02X}:{image[page * 4 : page * 4 + 4].hex().upper()}"
        for page in pages
    ]


def slug(value: object, limit: int = 48) -> str:
    """A safe, lowercase, ASCII filename part."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return text[:limit].strip("-")


def tag_slug(spool: dict, image: bytes) -> str:
    """A unique, sortable, human-readable filename stem.

    Spool id first (unique and sorts naturally), then vendor, material, the
    vendor's product name and the exact RGB, e.g.
    ``0015-elegoo-petg-rapid-black-000000``.
    """
    filament = spool.get("filament") or {}
    vendor = (filament.get("vendor") or {}).get("name")
    name = filament.get("name")
    base = resolve_profile(spool).base
    color = bytes(image[0x50:0x53]).hex().upper()
    parts = [
        f"{int(spool.get('id') or 0):04d}",
        slug(vendor, 24),
        slug(base, 12),
        slug(name, 40),
        color,
    ]
    stem = "-".join(part for part in parts if part)
    return stem[:120].rstrip("-")


def spool_summary(spool: dict, image: bytes, *, material: str | None = None,
                  subtype: str | None = None, url_only: bool = False,
                  profile: Profile | None = None, colors: bool = False) -> str:
    filament = spool.get("filament") or {}
    profile = profile or resolve_profile(spool, material, subtype)
    base, picked_subtype = profile.base, profile.subtype
    mat_code, sub_code = profile.material_code, profile.subtype_code
    r, g, b = image[0x50], image[0x51], image[0x52]
    low = int.from_bytes(image[0x54:0x56], "big")
    high = int.from_bytes(image[0x56:0x58], "big")
    weight = int.from_bytes(image[0x5E:0x60], "big")
    diameter = int.from_bytes(image[0x5C:0x5E], "big")
    name = " ".join(
        x for x in ((filament.get("vendor") or {}).get("name"), filament.get("material"),
                    filament.get("name")) if x
    )
    block = (
        "pages 4-15 (NDEF URL only; factory block 16-39 untouched)"
        if url_only
        else "pages 16-39 (0x40-0x9F)"
    )
    colour = colour_marker((r, g, b), colors=colors)
    not_written = " (not written)" if url_only else ""
    return (
        f"Spool {spool.get('id')}: {name or '(unnamed)'}\n"
        f"  material: {base} (0x{mat_code:08X}), subtype: {picked_subtype} "
        f"(0x{sub_code:04X}){not_written}\n"
        f"  colour:   {colour}\n"
        f"  nozzle:   {low}-{high} C\n"
        f"  weight:   {weight} g, diameter {diameter / 100:.2f} mm\n"
        f"  block:    {block}"
    )


def spool_extra(spool: dict) -> dict:
    extra = spool.get("extra")
    return extra if isinstance(extra, dict) else {}


def decode_extra(raw):
    """Spoolman sends every extra value as a JSON-encoded string; decode it.

    Raw values are accepted too, so hand-written fixtures still work.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def extra_value(spool: dict, key: str, default=None):
    extra = spool_extra(spool)
    if key not in extra:
        return default
    value = decode_extra(extra[key])
    return default if value is None else value


def extra_text(spool: dict, key: str) -> str | None:
    """A text/choice extra from the spool or its filament, decoded."""
    filament = spool.get("filament") or {}
    for container in (spool, filament):
        extra = container.get("extra")
        if isinstance(extra, dict) and key in extra:
            value = decode_extra(extra[key])
            if value not in (None, ""):
                return str(value)
    return None


def spool_has_tag(spool: dict) -> bool:
    return bool(extra_value(spool, TAG_FIELD, False))


def spool_tag_source(spool: dict) -> str | None:
    value = extra_value(spool, TAG_SOURCE_FIELD)
    return str(value) if value else None


def filament_key(spool: dict) -> tuple | None:
    """What makes two spools the same filament; None when Spoolman gives nothing."""
    filament = spool.get("filament") or {}
    if filament.get("id") is not None:
        return ("id", filament.get("id"))
    profile = normalize_text(filament.get("material"), filament.get("name"))
    if not profile:
        return None
    colour = str(filament.get("color_hex") or filament.get("multi_color_hexes") or "")
    return ("profile", profile, colour.lstrip("#")[:6].upper())


def tagged_spool_for(spools: list[dict], spool: dict) -> dict | None:
    """The spool whose tag already covers this filament, if any."""
    key = filament_key(spool)
    if key is None:
        return None
    spool_id = int(spool.get("id") or 0)
    for other in spools:
        if int(other.get("id") or 0) == spool_id:
            continue
        if spool_has_tag(other) and filament_key(other) == key:
            return other
    return None


def newest_first(spools: list[dict]) -> list[dict]:
    """Newest Spoolman 'registered' timestamp first; ties by newest id."""
    return sorted(
        spools,
        key=lambda item: (str(item.get("registered") or ""), int(item.get("id") or 0)),
        reverse=True,
    )


def spool_line(spool: dict, *, colors: bool = False) -> str:
    filament = spool.get("filament") or {}
    vendor = (filament.get("vendor") or {}).get("name")
    descriptor = " ".join(
        str(part) for part in (vendor, filament.get("material"), filament.get("name")) if part
    ) or "(unnamed filament)"
    colour = colour_marker(spool_colour(spool), colors=colors)
    suffix = f"  {colour}" if colour else ""
    return f"{int(spool.get('id') or 0):>4}  {descriptor}{suffix}"


def spool_status(spool: dict, spools: list[dict]) -> str:
    if spool_has_tag(spool):
        source = spool_tag_source(spool)
        return f"tag ({source})" if source else "tag"
    other = tagged_spool_for(spools, spool)
    if other is not None:
        return f"tag on #{int(other.get('id') or 0)}"
    return ""


def print_menu(spools: list[dict], say=print, *, colors: bool = False) -> None:
    say("\nSpoolman spools, newest registered first:")
    for spool in spools:
        status = spool_status(spool, spools)
        if status:
            if colors:
                code = "33" if status.startswith("tag on ") else "32"
                status = f"\x1b[{code}m{status}\x1b[0m"
            suffix = f"  [{status}]"
        else:
            suffix = ""
        say(f"  {spool_line(spool, colors=colors)}{suffix}")


def _request(url: str, *, auth: tuple[str, str] | None, method: str = "GET",
             body: bytes | None = None, timeout: float = 10) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if auth:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise TagError(f"Cannot reach {url}: {exc.reason}") from exc


def fetch_spool(base_url: str, spool_id: int, auth: tuple[str, str] | None) -> dict:
    status, body = _request(f"{base_url.rstrip('/')}/api/v1/spool/{spool_id}", auth=auth)
    if status != 200:
        raise TagError(f"Spoolman answered HTTP {status} for spool {spool_id}: {body[:200]!r}")
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise TagError(f"Spoolman returned invalid JSON: {exc}") from exc


def load_json(path: Path) -> dict | list:
    try:
        return json.loads(path.read_text())
    except OSError as exc:
        raise TagError(f"Cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise TagError(f"{path} is not valid JSON: {exc}") from exc


def fetch_spools(base_url: str, auth: tuple[str, str] | None) -> list[dict]:
    status, body = _request(
        f"{base_url.rstrip('/')}/api/v1/spool?allow_archived=true", auth=auth
    )
    if status != 200:
        raise TagError(f"Spoolman answered HTTP {status} for the spool list: {body[:200]!r}")
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise TagError(f"Spoolman returned invalid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise TagError("Spoolman's spool list is not a JSON array")
    return data


def write_tag(image: bytes, reader: str, *, url_only: bool = False) -> str:
    try:
        import nfc
        import nfc.tag.tt2
    except ImportError as exc:
        raise TagError("--write needs nfcpy: venv/bin/pip install nfcpy") from exc

    pages = NDEF_PAGES if url_only else FULL_PAGES
    print(f"Waiting for a tag on {reader} ...", file=sys.stderr)
    with nfc.ContactlessFrontend(reader) as clf:
        tag = clf.connect(rdwr={"on-connect": lambda tag: False, "targets": ["106A"]})
        if not isinstance(tag, nfc.tag.tt2.Type2Tag):
            raise TagError(f"Not a Type 2 tag (got {type(tag).__name__}); use NTAG213/215/216")
        uid = tag.identifier.hex().upper()
        for page in pages:
            tag.write(page, image[page * 4 : page * 4 + 4])
        # Read back the whole written area in 4-page chunks.
        for page in range(pages.start, pages.stop, 4):
            got = bytes(tag.read(page))
            want = image[page * 4 : (page + 4) * 4]
            if got[: len(want)] != want:
                raise TagError(f"Read-back mismatch at page {page}: {got.hex()} != {want.hex()}")
        return uid


def read_tag(reader: str) -> tuple[str, bytes]:
    try:
        import nfc
        import nfc.tag.tt2
    except ImportError as exc:
        raise TagError("--read needs nfcpy: venv/bin/pip install nfcpy") from exc
    print(f"Waiting for a tag on {reader} ...", file=sys.stderr)
    with nfc.ContactlessFrontend(reader) as clf:
        tag = clf.connect(rdwr={"on-connect": lambda tag: False, "targets": ["106A"]})
        if not isinstance(tag, nfc.tag.tt2.Type2Tag):
            raise TagError(f"Not a Type 2 tag (got {type(tag).__name__})")
        image = bytearray(180)
        for page in range(0, 40, 4):
            image[page * 4 : (page + 4) * 4] = bytes(tag.read(page))
        for page in range(40, 45):
            try:
                image[page * 4 : page * 4 + 4] = bytes(tag.read(page))[:4]
            except Exception:  # config pages may not be readable
                break
        return tag.identifier.hex().upper(), bytes(image)


def link_tag(base_url: str, spool_id: int, uid: str,
             auth: tuple[str, str] | None) -> None:
    body = json.dumps({"uid": uid, "format": "ntag"}).encode()
    status, reply = _request(
        f"{base_url.rstrip('/')}/api/v1/spool/{spool_id}/tag",
        auth=auth, method="POST", body=body,
    )
    if status == 201:
        print(f"Linked tag {uid} to spool {spool_id} in Spoolman.", file=sys.stderr)
    elif status == 409:
        raise TagError(f"Tag {uid} is already linked elsewhere: {reply[:300]!r}")
    else:
        raise TagError(f"Spoolman refused to link the tag (HTTP {status}): {reply[:300]!r}")


def fetch_extra_fields(base_url: str, entity: str,
                       auth: tuple[str, str] | None) -> set[str]:
    """The extra-field keys Spoolman accepts for an entity ('spool', 'filament')."""
    status, body = _request(
        f"{base_url.rstrip('/')}/api/v1/field/{entity}", auth=auth
    )
    if status != 200:
        raise TagError(
            f"Spoolman answered HTTP {status} for its {entity} extra fields"
        )
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise TagError(f"Spoolman returned invalid JSON for its extra fields: {exc}") from exc
    if not isinstance(data, list):
        raise TagError(f"Spoolman's {entity} extra-field list is not a JSON array")
    return {
        str(field["key"])
        for field in data
        if isinstance(field, dict) and field.get("key")
    }


def fetch_spool_fields(base_url: str, auth: tuple[str, str] | None) -> set[str]:
    return fetch_extra_fields(base_url, "spool", auth)


def fetch_filament_fields(base_url: str, auth: tuple[str, str] | None) -> set[str]:
    return fetch_extra_fields(base_url, "filament", auth)


def require_tag_field(fields: set[str]) -> None:
    if TAG_FIELD not in fields:
        raise TagError(
            f"Spoolman has no spool extra field {TAG_FIELD!r}. In Spoolman open "
            "Settings -> Extra Fields -> Spools and add it as Boolean. Optionally "
            f"add {TAG_SOURCE_FIELD} (Choice: {TAG_SOURCE_FACTORY}, {TAG_SOURCE_WRITTEN}) "
            f"and {TAG_WRITTEN_AT_FIELD} (Text). Then try again."
        )


def _now_iso() -> str:
    return (
        datetime.now(UTC).replace(microsecond=0).isoformat()
        .replace("+00:00", "Z")
    )


def patch_extra(base_url: str, entity: str, entity_id: int, extra: dict,
                auth: tuple[str, str] | None) -> None:
    """PATCH only these extra keys; Spoolman 0.22+ merges them per key."""
    body = json.dumps({"extra": extra}).encode()
    status, reply = _request(
        f"{base_url.rstrip('/')}/api/v1/{entity}/{entity_id}",
        auth=auth, method="PATCH", body=body,
    )
    if not 200 <= status < 300:
        raise TagError(
            f"Spoolman refused to update {entity} {entity_id} (HTTP {status}): "
            f"{reply[:300]!r}"
        )


def patch_spool_extra(base_url: str, spool_id: int, extra: dict,
                      auth: tuple[str, str] | None) -> None:
    patch_extra(base_url, "spool", spool_id, extra, auth)


def patch_filament_extra(base_url: str, filament_id: int, extra: dict,
                         auth: tuple[str, str] | None) -> None:
    patch_extra(base_url, "filament", filament_id, extra, auth)


def mark_spool_tagged(base_url: str, spool_id: int, source: str, fields: set[str],
                      auth: tuple[str, str] | None, *, when: str | None = None) -> None:
    # Spoolman's extra values are JSON-encoded strings on the wire.
    extra: dict = {TAG_FIELD: json.dumps(True)}
    if TAG_SOURCE_FIELD in fields:
        extra[TAG_SOURCE_FIELD] = json.dumps(source)
    if TAG_WRITTEN_AT_FIELD in fields:
        extra[TAG_WRITTEN_AT_FIELD] = json.dumps(when or _now_iso())
    patch_spool_extra(base_url, spool_id, extra, auth)


def mark_spool_untagged(base_url: str, spool_id: int,
                        auth: tuple[str, str] | None) -> None:
    # A JSON-encoded false works on every Spoolman version that has extra fields;
    # null (clear) only exists in newer releases.
    patch_spool_extra(base_url, spool_id, {TAG_FIELD: json.dumps(False)}, auth)


def clipboard_command() -> list[str] | None:
    """The first available clipboard tool for this platform, if any."""
    if sys.platform == "darwin":
        candidates = (("pbcopy",),)
    elif os.name == "nt":
        candidates = (("clip",), ("clip.exe",))
    else:
        candidates = (
            ("wl-copy",),
            ("xclip", "-selection", "clipboard"),
            ("xsel", "--clipboard", "--input"),
            ("clip.exe",),
        )
    for command in candidates:
        if shutil.which(command[0]):
            return list(command)
    return None


def copy_to_clipboard(text: str) -> str | None:
    """Copy text; return the command used, or None when no tool worked."""
    command = clipboard_command()
    if command is None:
        return None
    try:
        subprocess.run(command, input=text, text=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return " ".join(command)


def _prompt(ask, text: str) -> str:
    try:
        return ask(text)
    except EOFError:
        return ""


def _yes(answer: str) -> bool:
    return answer.strip().lower() in ("y", "yes")


def _yes_default(answer: str) -> bool:
    """An empty answer means yes; only an explicit no declines."""
    return not answer.strip() or _yes(answer)


def _pick_spool(candidates: list[dict], ask, say, prompt: str) -> dict | None:
    answer = _prompt(ask, prompt).strip()
    if not answer:
        return None
    try:
        wanted = int(answer)
    except ValueError:
        say("Enter a spool id, or leave it empty to cancel.")
        return None
    for spool in candidates:
        if int(spool.get("id") or 0) == wanted:
            return spool
    say(f"Spool {wanted} is not in this list.")
    return None


def _tag_kind(args, ask) -> tuple[bool, str]:
    """Return (url_only, nfc_tag_source)."""
    if args.url_only:
        return True, TAG_SOURCE_FACTORY
    answer = _prompt(
        ask,
        "Tag type: [b]lank NTAG (full Elegoo block) or [s]tock Elegoo "
        "(keep factory block)? [b] ",
    ).strip().lower()
    if answer.startswith("s"):
        return True, TAG_SOURCE_FACTORY
    return False, TAG_SOURCE_WRITTEN


def _choose_profile(spool: dict, profile: Profile, ask, say) -> Profile | None:
    """Ask for the missing Elegoo subtype; None cancels."""
    filament = spool.get("filament") or {}
    label = " ".join(
        str(part) for part in (
            (filament.get("vendor") or {}).get("name"),
            filament.get("material"),
            filament.get("name"),
        ) if part
    ) or "(unnamed filament)"
    if profile.base == "PLA":
        answer = _prompt(
            ask,
            f"Spoolman says {label}. Is this Elegoo PLA Basic? [Y/n] ",
        )
        if not answer.strip() or _yes(answer):
            return Profile(
                "PLA", "PLA BASIC", MATERIAL_CODES["PLA"],
                SUBTYPE_CODES["PLA BASIC"], "ambiguous",
            )
    examples = ", ".join(sorted(subtypes_for(profile.base))[:4])
    while True:
        answer = _prompt(
            ask,
            f"Elegoo subtype for {profile.base} (for example {examples}); "
            "leave empty to cancel: ",
        )
        if not answer.strip():
            return None
        try:
            subtype, code = pick_subtype(profile.base, answer)
        except TagError as exc:
            say(f"error: {exc}")
            continue
        return Profile(
            profile.base, subtype, MATERIAL_CODES[profile.base], code, "ambiguous"
        )


def _offer_save_profile(spools: list[dict], spool: dict, profile: Profile,
                        filament_fields: set[str], args,
                        auth: tuple[str, str] | None, *, ask, say) -> None:
    """Offer to remember a prompted subtype on the filament; never fatal."""
    if profile.source != "ambiguous":
        return
    filament = spool.get("filament") or {}
    filament_id = filament.get("id")
    if filament_id is None:
        say("Cannot save the profile: Spoolman did not give a filament id.")
        return
    if "elegoo_subtype" not in filament_fields:
        say(
            "Not saved: add elegoo_subtype (Text) under Settings -> Extra Fields "
            "-> Filaments to remember this choice."
        )
        return
    answer = _prompt(
        ask,
        f"Save {profile.subtype} as this filament's elegoo_subtype? [Y/n] ",
    )
    if answer.strip() and not _yes(answer):
        return
    try:
        patch_filament_extra(
            args.spoolman, int(filament_id),
            {"elegoo_subtype": json.dumps(profile.subtype)}, auth,
        )
    except TagError as exc:
        say(f"warning: the tag is written, but the profile was not saved: {exc}")
        return
    for item in spools:
        other = item.get("filament") or {}
        if other.get("id") != filament_id:
            continue
        extra = other.setdefault("extra", {})
        if isinstance(extra, dict):
            extra["elegoo_subtype"] = json.dumps(profile.subtype)
    say(f"Saved {profile.subtype} as elegoo_subtype on filament {filament_id}.")


def write_spool(spool: dict, spools: list[dict], args,
                auth: tuple[str, str] | None, fields: set[str],
                filament_fields: set[str], *, ask=input, say=print,
                copy=copy_to_clipboard, colors: bool = False) -> None:
    spool_id = int(spool.get("id") or 0)
    url = f"{args.url_base.rstrip('/')}/spool/show/{spool_id}"
    url_only, source = _tag_kind(args, ask)
    if url_only:
        # A stock tag keeps its factory filament block; no profile decision.
        profile = resolve_profile(spool)
        write_profile = url_only_profile(profile)
    else:
        profile = resolve_profile(spool)
        if profile.ambiguous:
            chosen = _choose_profile(spool, profile, ask, say)
            if chosen is None:
                say("Skipped.")
                return
            profile = chosen
        write_profile = profile
    image = build_image(spool, url=url, profile=write_profile)
    say("\n" + spool_summary(spool, image, url_only=url_only, profile=profile,
                             colors=colors))
    say(f"  NDEF URL: {url}")
    if not _yes_default(_prompt(ask, f"Write spool #{spool_id} to this tag? [Y/n] ")):
        say("Skipped.")
        return

    commands = a2_commands(image, url_only=url_only)
    via = copy(", ".join(commands))
    if via:
        say(f"Copied {len(commands)} A2 commands to the clipboard ({via}).")
        say("Paste them into NFC Tools -> Advanced (A2), then write the tag.")
    else:
        say("Could not copy to the clipboard; paste these commands into NFC Tools:")
        say(", ".join(commands))
    if not _yes_default(_prompt(ask, "Did the tag write correctly? [Y/n] ")):
        say("No marker written; the spool is unchanged.")
        return

    mark_spool_tagged(args.spoolman, spool_id, source, fields, auth)
    extra = spool.setdefault("extra", {})
    if isinstance(extra, dict):
        extra[TAG_FIELD] = json.dumps(True)
        extra[TAG_SOURCE_FIELD] = json.dumps(source)
    say(f"Spool #{spool_id} is now marked as tagged.")
    if not url_only:
        _offer_save_profile(
            spools, spool, profile, filament_fields, args, auth, ask=ask, say=say
        )


def move_tag(spools: list[dict], args, auth: tuple[str, str] | None, fields: set[str],
             *, ask=input, say=print, copy=copy_to_clipboard,
             colors: bool = False) -> None:
    tagged = [spool for spool in spools if spool_has_tag(spool)]
    if not tagged:
        say("No spool is marked as tagged; nothing to move.")
        return
    say("\nTagged spools:")
    for spool in tagged:
        say(f"  {spool_line(spool, colors=colors)}")

    source_spool = _pick_spool(tagged, ask, say, "Move the tag from which spool id? ")
    if source_spool is None:
        return
    source_id = int(source_spool.get("id") or 0)
    key = filament_key(source_spool)
    targets = [
        spool for spool in spools
        if not spool_has_tag(spool)
        and int(spool.get("id") or 0) != source_id
        and key is not None
        and filament_key(spool) == key
    ]
    if not targets:
        say(
            f"No untagged spool has the same filament as #{source_id}. "
            "Add the replacement spool first."
        )
        return
    say(f"\nIdentical replacement spools for #{source_id}, newest first:")
    for spool in targets:
        say(f"  {spool_line(spool, colors=colors)}")
    target = _pick_spool(targets, ask, say, "Move the tag to which spool id? ")
    if target is None:
        return
    target_id = int(target.get("id") or 0)
    if not _yes(_prompt(
        ask,
        f"Move the tag from #{source_id} to #{target_id}? "
        "Only the NDEF URL is rewritten. [y/N] ",
    )):
        say("Skipped.")
        return

    url = f"{args.url_base.rstrip('/')}/spool/show/{target_id}"
    source_profile = resolve_profile(source_spool)
    url_profile = url_only_profile(source_profile)
    commands = a2_commands(
        build_image(target, url=url, profile=url_profile), url_only=True
    )
    via = copy(", ".join(commands))
    if via:
        say(f"Copied {len(commands)} A2 commands to the clipboard ({via}).")
        say("Paste them into NFC Tools -> Advanced (A2), then write the tag.")
    else:
        say("Could not copy to the clipboard; paste these commands into NFC Tools:")
        say(", ".join(commands))
    if not _yes_default(_prompt(ask, "Did the URL write correctly? [Y/n] ")):
        say("No marker moved; the spools are unchanged.")
        return

    source = spool_tag_source(source_spool) or TAG_SOURCE_WRITTEN
    mark_spool_tagged(args.spoolman, target_id, source, fields, auth)
    mark_spool_untagged(args.spoolman, source_id, auth)
    source_extra = source_spool.setdefault("extra", {})
    target_extra = target.setdefault("extra", {})
    if isinstance(source_extra, dict):
        source_extra[TAG_FIELD] = json.dumps(False)
    if isinstance(target_extra, dict):
        target_extra[TAG_FIELD] = json.dumps(True)
        target_extra[TAG_SOURCE_FIELD] = json.dumps(source)
    say(f"Moved the tag marker from #{source_id} to #{target_id}.")


def interactive(args, auth: tuple[str, str] | None, *, ask=input, say=print,
                copy=copy_to_clipboard, colors: bool | None = None) -> int:
    """Tag spools one at a time, newest first, with A2 commands on the clipboard."""
    args.url_base = phone_url_base(args)
    if colors is None:
        colors = colours_enabled()
    fields = fetch_spool_fields(args.spoolman, auth)
    require_tag_field(fields)
    try:
        filament_fields = fetch_filament_fields(args.spoolman, auth)
    except TagError as exc:
        say(f"warning: {exc}")
        filament_fields = set()
    if "elegoo_subtype" not in filament_fields:
        say(
            "Note: add elegoo_subtype (Text) under Settings -> Extra Fields -> "
            "Filaments to remember a chosen Elegoo profile."
        )

    spools = [
        spool for spool in fetch_spools(args.spoolman, auth)
        if args.include_archived or not spool.get("archived")
    ]
    spools = newest_first(spools)
    if not spools:
        raise TagError("Spoolman has no active spools to tag")

    while True:
        print_menu(spools, say, colors=colors)
        choice = _prompt(ask, "\nSpool id, m to move a tag, q to quit: ").strip().lower()
        if choice in ("", "q", "quit"):
            return 0
        if choice == "m":
            try:
                move_tag(spools, args, auth, fields, ask=ask, say=say, copy=copy,
                         colors=colors)
            except TagError as exc:
                say(f"error: {exc}")
            continue
        try:
            wanted = int(choice)
        except ValueError:
            say("Enter a spool id from the list, m, or q.")
            continue
        spool = next(
            (item for item in spools if int(item.get("id") or 0) == wanted), None
        )
        if spool is None:
            say(f"No spool {wanted} in the list.")
            continue
        if spool_has_tag(spool):
            if not _yes(_prompt(
                ask,
                f"Spool {wanted} already has a tag. Rewrite it? [y/N] ",
            )):
                continue
        else:
            other = tagged_spool_for(spools, spool)
            if other is not None:
                say(
                    f"Spool {wanted} is not offered: its filament already has a tag on "
                    f"#{int(other.get('id') or 0)}. Use m to move that tag."
                )
                continue
        try:
            write_spool(spool, spools, args, auth, fields, filament_fields,
                        ask=ask, say=say, copy=copy, colors=colors)
        except TagError as exc:
            say(f"error: {exc}")


def run_all(args, auth: tuple[str, str] | None) -> int:
    """Write one ready-to-paste A2 file and one .bin per Spoolman spool."""
    if args.spool_id:
        raise TagError("--all uses every spool; drop --spool-id")
    if args.write or args.link:
        raise TagError("--all only writes files; batch writing tags one at a time is not scripted")
    if args.plain or args.no_files:
        raise TagError("--all writes one file per spool; --plain/--no-files are for one spool")
    if args.material or args.subtype:
        raise TagError("--all maps each spool; use the single-spool mode for overrides")

    if args.from_json:
        data = load_json(args.from_json)
        spools = data if isinstance(data, list) else [data]
    else:
        spools = fetch_spools(args.spoolman, auth)

    archived = [s for s in spools if s.get("archived")]
    if not args.include_archived:
        spools = [s for s in spools if not s.get("archived")]

    out_dir = args.out_dir or Path("elegoo-tags")
    out_dir.mkdir(parents=True, exist_ok=True)
    use_colour = colours_enabled()

    rows: list[tuple] = []
    errors: list[tuple] = []
    for spool in sorted(spools, key=lambda s: int(s.get("id") or 0)):
        sid = int(spool.get("id") or 0)
        try:
            profile = resolve_profile(spool)
            if profile.ambiguous and not args.url_only:
                raise AmbiguousProfile(spool, profile)
            url = None
            if args.url_base:
                url = f"{args.url_base.rstrip('/')}/spool/show/{sid}"
            write_profile = url_only_profile(profile) if args.url_only else profile
            image = build_image(spool, url=url, profile=write_profile)
            stem = tag_slug(spool, image) + ("-url" if args.url_only else "")
            a2_path = out_dir / f"{stem}.a2.txt"
            bin_path = out_dir / f"{stem}.bin"
            commands = a2_commands(image, url_only=args.url_only)
            a2_path.write_text(", ".join(commands) + "\n", encoding="ascii")
            bin_path.write_bytes(image)

            filament = spool.get("filament") or {}
            base, subtype = profile.base, profile.subtype
            rgb = (image[0x50], image[0x51], image[0x52])
            colour_hex = f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
            colour_text = colour_marker(rgb, colors=use_colour)
            vendor = (filament.get("vendor") or {}).get("name") or ""
            name = filament.get("name") or ""
            rows.append((sid, a2_path.name, vendor, base, subtype, colour_hex, name,
                         url or ""))
            print(f"  {sid:>4}  {a2_path.name}  {base}/{subtype} {colour_text}")
        except (TagError, OSError) as exc:
            errors.append((sid, str(exc)))
            print(f"  {sid:>4}  ERROR: {exc}", file=sys.stderr)

    manifest = out_dir / "index.tsv"
    lines = ["spool_id\tfile\tvendor\tmaterial\tsubtype\tcolor\tname\turl"]
    for row in rows:
        lines.append("\t".join(str(value).replace("\t", " ").replace("\n", " ") for value in row))
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\nWrote {len(rows)} tag file(s) to {out_dir}")
    print(f"Manifest: {manifest}")
    if archived and not args.include_archived:
        print(f"Skipped {len(archived)} archived spool(s); use --include-archived to include them.")
    if errors:
        print(f"{len(errors)} spool(s) could not be built:", file=sys.stderr)
        for sid, reason in errors:
            print(f"  {sid}: {reason}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spoolman", default="http://localhost:7912",
                        help="Spoolman base URL (default: http://localhost:7912)")
    parser.add_argument("--spool-id", type=int, help="Spoolman spool id")
    parser.add_argument("--all", action="store_true",
                        help="write one ready-to-paste A2 file and one .bin per spool")
    parser.add_argument("--interactive", action="store_true",
                        help="tag spools one at a time; A2 commands go to the clipboard")
    parser.add_argument("--include-archived", action="store_true",
                        help="with --all or --interactive, include archived spools "
                             "(skipped by default)")
    parser.add_argument("--from-json", type=Path,
                        help="read the spool object from a JSON file instead of Spoolman")
    parser.add_argument("--user", help="Spoolman basic-auth user (reverse proxy)")
    parser.add_argument("--password", help="Spoolman basic-auth password")
    parser.add_argument("--material", help="override Elegoo base material (PLA, PETG, ...)")
    parser.add_argument("--subtype", help="override Elegoo subtype (PLA-CF, RAPID PETG, ...)")
    parser.add_argument("--url-base",
                        help="NDEF URL base + /spool/show/<id> (default: --spoolman; "
                             "set it when the phone uses another address)")
    parser.add_argument("--url-only", action="store_true",
                        help="write only the NDEF URL (pages 4-15); keep a stock "
                             "Elegoo tag's factory filament block")
    parser.add_argument("--write", action="store_true", help="write the tag with nfcpy")
    parser.add_argument("--read", action="store_true", help="read a tag and dump its pages")
    parser.add_argument("--link", action="store_true", help="link the written UID to the spool")
    parser.add_argument("--reader", default="usb", help="nfcpy reader path (default: usb)")
    parser.add_argument("--out-dir", type=Path,
                        help="where to write the files (default: . for one spool, "
                             "elegoo-tags for --all)")
    parser.add_argument("--no-files", action="store_true", help="print only, write no files")
    parser.add_argument("--plain", action="store_true",
                        help="print only the A2 commands (no summary, no files); "
                             "use with --a2-oneline for one line")
    parser.add_argument("--a2-oneline", action="store_true",
                        help="print the A2 commands comma-separated for NFC Tools")
    args = parser.parse_args()
    if args.plain:
        args.no_files = True

    auth = (args.user, args.password) if args.user else None

    if args.interactive:
        conflicts = [
            name for name, given in (
                ("--spool-id", args.spool_id is not None),
                ("--all", args.all),
                ("--from-json", args.from_json is not None),
                ("--read", args.read),
                ("--plain", args.plain),
                ("--no-files", args.no_files),
                ("--a2-oneline", args.a2_oneline),
                ("--write", args.write),
                ("--link", args.link),
                ("--material", args.material is not None),
                ("--subtype", args.subtype is not None),
            ) if given
        ]
        if conflicts:
            parser.error(
                "--interactive cannot be combined with " + ", ".join(conflicts)
            )
        return interactive(args, auth)

    if args.url_only and args.read:
        parser.error("--url-only cannot be combined with --read")
    if args.url_only:
        args.url_base = phone_url_base(args)

    if args.all:
        if args.read:
            parser.error("--all cannot be combined with --read")
        return run_all(args, auth)

    if args.read:
        uid, image = read_tag(args.reader)
        print(f"UID: {uid}")
        for page in range(0, 45):
            if page * 4 >= len(image):
                break
            data = image[page * 4 : page * 4 + 4]
            print(f"{page:03X}: {data.hex(' ').upper()}")
        return 0

    if args.from_json:
        data = load_json(args.from_json)
        if isinstance(data, list):
            raise TagError("--from-json contains a list; use --all for a batch")
        spool = data
        spool_id = args.spool_id or spool.get("id")
        if not isinstance(spool_id, int):
            parser.error("--spool-id is required when the JSON file has no id")
    else:
        if not args.spool_id:
            parser.error("--spool-id is required unless --read or --from-json is used")
        spool_id = args.spool_id
        spool = fetch_spool(args.spoolman, spool_id, auth)

    url = None
    if args.url_base:
        url = f"{args.url_base.rstrip('/')}/spool/show/{spool_id}"
    profile = resolve_profile(spool, args.material, args.subtype)
    if args.url_only:
        write_profile = url_only_profile(profile)
    else:
        if profile.ambiguous:
            raise AmbiguousProfile(spool, profile)
        write_profile = profile
    image = build_image(spool, url=url, profile=write_profile)

    commands = a2_commands(image, url_only=args.url_only)

    if not args.plain:
        print(spool_summary(spool, image, profile=profile, url_only=args.url_only,
                            colors=colours_enabled()))
        if url:
            print(f"  NDEF URL: {url}")
        pages = "4-15 (URL only)" if args.url_only else "4-39"
        print(
            f"\nA2 page-write commands (pages {pages} decimal, "
            f"{len(commands)} commands):"
        )

    if args.a2_oneline:
        print(", ".join(commands))
    else:
        print("\n".join(commands))

    if not args.no_files:
        out_dir = args.out_dir or Path(".")
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"elegoo-tag-spool-{spool_id}" + ("-url" if args.url_only else "")
        bin_path = out_dir / f"{stem}.bin"
        a2_path = out_dir / f"{stem}.a2.txt"
        bin_path.write_bytes(image)
        a2_path.write_text("\n".join(commands) + "\n", encoding="ascii")
        print(f"Wrote {bin_path} and {a2_path}", file=sys.stderr)

    if args.write:
        uid = write_tag(image, args.reader, url_only=args.url_only)
        print(f"Wrote and verified tag UID {uid}.", file=sys.stderr)
        if args.link:
            link_tag(args.spoolman, spool_id, uid, auth)

    if not args.plain:
        print(
            "\nPages 0-3 (UID/CC) and 40-44 (config) were not written. "
            "Test one tag before writing a batch.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except TagError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        raise SystemExit(130)
