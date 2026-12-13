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

    # put a short Spoolman URL in the free NDEF area as well
    python3 scripts/spoolman_elegoo_tag.py --spoolman http://spoolman.local:7912 \
        --spool-id 12 --url-base http://spoolman.local:7912 --write --link

Requires Python 3.10+ and only the standard library for the dry run.  --write
needs nfcpy and a supported reader (ACR122U, PN532, RC-S380, ...):

    venv/bin/pip install nfcpy

Pages 0-3 (UID, BCC, lock bytes, capability container) and pages 40-44 (NTAG
configuration) are never written.  Use an NTAG213 (native), NTAG215 or NTAG216.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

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
        if key in extra and extra[key] not in (None, ""):
            try:
                return float(extra[key])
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
) -> bytes:
    """Return the 180-byte tag image for a Spoolman spool dict."""
    filament = spool.get("filament") or {}
    base, _picked_subtype, mat_code, sub_code = pick_material(spool)
    if material:
        key = normalize_text(material)
        if key not in MATERIAL_CODES:
            raise TagError(f"Unknown Elegoo material {material!r}")
        base, mat_code = key, MATERIAL_CODES[key]
        _picked_subtype, sub_code = pick_subtype(base, subtype)
    elif subtype:
        _picked_subtype, sub_code = pick_subtype(base, subtype)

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


def a2_commands(image: bytes) -> list[str]:
    """One A2 page-write command per page 4..39 (the full user area)."""
    return [
        f"A2:{page:02X}:{image[page * 4 : page * 4 + 4].hex().upper()}"
        for page in range(4, 40)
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
    base, _, _, _ = pick_material(spool)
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
                  subtype: str | None = None) -> str:
    filament = spool.get("filament") or {}
    base, picked_subtype, mat_code, sub_code = pick_material(spool)
    if material:
        base = normalize_text(material)
        mat_code = MATERIAL_CODES[base]
        picked_subtype, sub_code = pick_subtype(base, subtype)
    elif subtype:
        picked_subtype, sub_code = pick_subtype(base, subtype)
    r, g, b = image[0x50], image[0x51], image[0x52]
    low = int.from_bytes(image[0x54:0x56], "big")
    high = int.from_bytes(image[0x56:0x58], "big")
    weight = int.from_bytes(image[0x5E:0x60], "big")
    diameter = int.from_bytes(image[0x5C:0x5E], "big")
    name = " ".join(
        x for x in ((filament.get("vendor") or {}).get("name"), filament.get("material"),
                    filament.get("name")) if x
    )
    return (
        f"Spool {spool.get('id')}: {name or '(unnamed)'}\n"
        f"  material: {base} (0x{mat_code:08X}), subtype: {picked_subtype} (0x{sub_code:04X})\n"
        f"  colour:   #{r:02X}{g:02X}{b:02X}\n"
        f"  nozzle:   {low}-{high} C\n"
        f"  weight:   {weight} g, diameter {diameter / 100:.2f} mm\n"
        f"  block:    pages 16-39 (0x40-0x9F)"
    )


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


def write_tag(image: bytes, reader: str) -> str:
    try:
        import nfc
        import nfc.tag.tt2
    except ImportError as exc:
        raise TagError("--write needs nfcpy: venv/bin/pip install nfcpy") from exc

    print(f"Waiting for a tag on {reader} ...", file=sys.stderr)
    with nfc.ContactlessFrontend(reader) as clf:
        tag = clf.connect(rdwr={"on-connect": lambda tag: False, "targets": ["106A"]})
        if not isinstance(tag, nfc.tag.tt2.Type2Tag):
            raise TagError(f"Not a Type 2 tag (got {type(tag).__name__}); use NTAG213/215/216")
        uid = tag.identifier.hex().upper()
        for page in range(4, 40):
            tag.write(page, image[page * 4 : page * 4 + 4])
        # Read back the whole written area in 4-page chunks.
        for page in range(4, 40, 4):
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

    rows: list[tuple] = []
    errors: list[tuple] = []
    for spool in sorted(spools, key=lambda s: int(s.get("id") or 0)):
        sid = int(spool.get("id") or 0)
        try:
            url = None
            if args.url_base:
                url = f"{args.url_base.rstrip('/')}/spool/show/{sid}"
            image = build_image(spool, url=url)
            stem = tag_slug(spool, image)
            a2_path = out_dir / f"{stem}.a2.txt"
            bin_path = out_dir / f"{stem}.bin"
            commands = a2_commands(image)
            a2_path.write_text(", ".join(commands) + "\n", encoding="ascii")
            bin_path.write_bytes(image)

            filament = spool.get("filament") or {}
            base, subtype, _, _ = pick_material(spool)
            color = f"#{image[0x50]:02X}{image[0x51]:02X}{image[0x52]:02X}"
            vendor = (filament.get("vendor") or {}).get("name") or ""
            name = filament.get("name") or ""
            rows.append((sid, a2_path.name, vendor, base, subtype, color, name, url or ""))
            print(f"  {sid:>4}  {a2_path.name}  {base}/{subtype} {color}")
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
    parser.add_argument("--include-archived", action="store_true",
                        help="with --all, include archived spools (skipped by default)")
    parser.add_argument("--from-json", type=Path,
                        help="read the spool object from a JSON file instead of Spoolman")
    parser.add_argument("--user", help="Spoolman basic-auth user (reverse proxy)")
    parser.add_argument("--password", help="Spoolman basic-auth password")
    parser.add_argument("--material", help="override Elegoo base material (PLA, PETG, ...)")
    parser.add_argument("--subtype", help="override Elegoo subtype (PLA-CF, RAPID PETG, ...)")
    parser.add_argument("--url-base", help="write this base + /spool/show/<id> as an NDEF URI")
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
    image = build_image(spool, url=url, material=args.material, subtype=args.subtype)

    commands = a2_commands(image)

    if not args.plain:
        print(spool_summary(spool, image, material=args.material, subtype=args.subtype))
        if url:
            print(f"  NDEF URL: {url}")
        print("\nA2 page-write commands (pages 4-39 decimal = 04-27 hex, 36 commands):")

    if args.a2_oneline:
        print(", ".join(commands))
    else:
        print("\n".join(commands))

    if not args.no_files:
        out_dir = args.out_dir or Path(".")
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"elegoo-tag-spool-{spool_id}"
        bin_path = out_dir / f"{stem}.bin"
        a2_path = out_dir / f"{stem}.a2.txt"
        bin_path.write_bytes(image)
        a2_path.write_text("\n".join(commands) + "\n", encoding="ascii")
        print(f"Wrote {bin_path} and {a2_path}", file=sys.stderr)

    if args.write:
        uid = write_tag(image, args.reader)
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
