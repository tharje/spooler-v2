"""The Spoolman -> Elegoo Canvas tag image builder (scripts/spoolman_elegoo_tag.py)."""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from scripts.spoolman_elegoo_tag import (
    DEFAULT_TEMPS,
    SUBTYPE_CODES,
    TagError,
    a2_commands,
    build_image,
    pick_material,
    spool_summary,
    tag_slug,
)


def spool(**filament):
    base = {
        "id": 12,
        "initial_weight": 1200,
        "extra": {},
        "filament": {
            "material": "PETG",
            "name": "PETG Pro",
            "vendor": {"name": "Prusament"},
            "color_hex": "123457",
            "settings_extruder_temp": 240,
            "diameter": 1.75,
            "weight": 1000,
            "spool_weight": 200,
            "extra": {},
        },
    }
    base["filament"].update(filament)
    return base


def test_petg_pro_maps_to_the_petg_family_and_subtype():
    base, subtype, material, subtype_code = pick_material(spool())
    assert (base, subtype) == ("PETG", "PETG PRO")
    assert material == 0x80698471
    assert subtype_code == SUBTYPE_CODES["PETG PRO"]


@pytest.mark.parametrize(
    "material, expected_base, expected_subtype",
    [
        ("PLA", "PLA", "PLA"),
        ("PLA-CF", "PLA", "PLA-CF"),
        ("PLA+", "PLA", "PLA+"),
        ("RAPID PETG", "PETG", "RAPID PETG"),
        ("PAHT-CF", "PA", "PAHT-CF"),
        ("PPA-CF", "PPA", "PPA-CF"),
        ("TPU 95A", "TPU", "TPU 95A"),
    ],
)
def test_material_text_maps_to_the_longest_known_subtype(material, expected_base, expected_subtype):
    base, subtype, _, _ = pick_material(spool(material=material, name=""))
    assert (base, subtype) == (expected_base, expected_subtype)


@pytest.mark.parametrize(
    "material, name, expected_base, expected_subtype",
    [
        ("PETG", "RAPID Black", "PETG", "RAPID PETG"),
        ("PETG", "RAPID White", "PETG", "RAPID PETG"),
        ("PLA", "Matte White", "PLA", "PLA MATTE"),
        ("PLA", "Silk Silver", "PLA", "PLA SILK"),
        ("TPU", "Black 95A", "TPU", "TPU 95A"),
        ("PLA+", "White", "PLA", "PLA+"),
        ("PETG-CF", "Grey", "PETG", "PETG-CF"),
        # Generic marketing words do not promote a third-party spool.
        ("PLA", "Basic Texture Grey", "PLA", "PLA"),
        ("PLA", "PolyLite Pro", "PLA", "PLA"),
        # ... but the actual Elegoo product name still does.
        ("PLA", "PLA Basic", "PLA", "PLA BASIC"),
        ("PLA", "PLA Pro", "PLA", "PLA PRO"),
    ],
)
def test_material_and_name_words_find_the_subtype_in_any_order(
    material, name, expected_base, expected_subtype
):
    base, subtype, _, _ = pick_material(spool(material=material, name=name))
    assert (base, subtype) == (expected_base, expected_subtype)


def test_the_filament_block_carries_every_field_and_the_exact_colour():
    image = build_image(spool(), when=date(2026, 12, 12))
    assert len(image) == 180
    assert image[0x40] == 0x36
    assert image[0x41:0x45] == b"\xEE\xEE\xEE\xEE"
    assert image[0x48:0x4C] == (0x80698471).to_bytes(4, "big")
    assert image[0x4C:0x4E] == SUBTYPE_CODES["PETG PRO"].to_bytes(2, "big")
    assert image[0x50:0x53] == bytes.fromhex("123457")
    assert image[0x53] == 0xFF
    assert image[0x54:0x56] == (230).to_bytes(2, "big")
    assert image[0x56:0x58] == (250).to_bytes(2, "big")
    assert image[0x5C:0x5E] == (175).to_bytes(2, "big")
    assert image[0x5E:0x60] == (1000).to_bytes(2, "big")
    assert image[0x60] == 0x26 and image[0x61] == 0x12  # 2026-12, BCD


def test_default_temperature_is_used_without_a_spoolman_setting():
    image = build_image(
        spool(material="PLA", name="", settings_extruder_temp=None), when=date(2026, 1, 1)
    )
    assert image[0x54:0x56] == DEFAULT_TEMPS["PLA"][0].to_bytes(2, "big")
    assert image[0x56:0x58] == DEFAULT_TEMPS["PLA"][1].to_bytes(2, "big")


def test_explicit_extra_temperatures_win():
    item = spool()
    item["filament"]["extra"] = {"elegoo_min_temp": 235, "elegoo_max_temp": 255}
    image = build_image(item, when=date(2026, 1, 1))
    assert image[0x54:0x56] == (235).to_bytes(2, "big")
    assert image[0x56:0x58] == (255).to_bytes(2, "big")


def test_eight_digit_colour_drops_alpha():
    image = build_image(spool(color_hex="123457FF"), when=date(2026, 1, 1))
    assert image[0x50:0x53] == bytes.fromhex("123457")


def test_missing_colour_is_an_error():
    with pytest.raises(TagError, match="no colour"):
        build_image(spool(color_hex=None), when=date(2026, 1, 1))


def test_unknown_material_is_an_error():
    with pytest.raises(TagError, match="no Elegoo base material"):
        build_image(spool(material="Unobtainium", name=""), when=date(2026, 1, 1))


def test_subtype_must_belong_to_the_material():
    with pytest.raises(TagError, match="does not belong"):
        build_image(spool(), subtype="PLA-CF", when=date(2026, 1, 1))


def test_a2_commands_cover_the_whole_user_area():
    commands = a2_commands(build_image(spool()))
    assert len(commands) == 36
    assert commands[0].startswith("A2:04:")
    assert commands[-1].startswith("A2:27:")  # page 39 decimal
    assert all(len(command.split(":")[2]) == 8 for command in commands)


def test_ndef_url_lands_in_the_free_area_and_leaves_the_filament_block_intact():
    url = "http://192.168.1.50:7912/spool/show/12"
    image = build_image(spool(), url=url, when=date(2026, 1, 1))
    assert image[0x15] == 0x03
    assert image[0x17] == 0xD1
    assert image[0x1A] == 0x55
    assert image[0x1B] == 0x03  # http:// prefix
    assert url[len("http://") :].encode() in image
    assert image[0x40] == 0x36  # filament block untouched


def test_too_long_ndef_url_is_rejected():
    with pytest.raises(TagError, match="too long"):
        build_image(spool(), url="https://a-very-long-hostname.example/spool/show/12")


def test_summary_names_the_mapped_profile_and_colour():
    text = spool_summary(spool(), build_image(spool(), when=date(2026, 1, 1)))
    assert "Prusament PETG PETG Pro" in text
    assert "PETG PRO (0x0103)" in text
    assert "#123457" in text


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "spoolman_elegoo_tag.py"


def run_plain(tmp_path, *extra):
    source = tmp_path / "spool.json"
    source.write_text(json.dumps(spool()), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--plain", *extra],
        capture_output=True, text=True, check=True, cwd=tmp_path,
    )


def test_plain_one_line_is_only_the_a2_commands(tmp_path):
    result = run_plain(tmp_path, "--a2-oneline")
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("A2:04:")
    assert lines[0].count("A2:") == 36
    assert "Spool 12" not in result.stdout
    assert not list(tmp_path.glob("*.bin"))
    assert not list(tmp_path.glob("*.a2.txt"))


def test_plain_line_mode_is_one_command_per_line(tmp_path):
    result = run_plain(tmp_path)
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 36
    assert lines[0].startswith("A2:04:")
    assert lines[-1].startswith("A2:27:")
    assert all(" " not in line for line in lines)


def test_tag_slug_starts_with_the_id_and_names_the_spool():
    first = tag_slug(spool(), build_image(spool(), when=date(2026, 1, 1)))
    second = tag_slug({**spool(), "id": 13}, build_image({**spool(), "id": 13}))
    assert first == "0012-prusament-petg-petg-pro-123457"
    assert second.startswith("0013-")
    assert first != second


def run_all(tmp_path, spools, *extra, check=True):
    source = tmp_path / "spools.json"
    source.write_text(json.dumps(spools), encoding="utf-8")
    out = tmp_path / "tags"
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--all",
         "--out-dir", str(out), *extra],
        capture_output=True, text=True, check=check, cwd=tmp_path,
    ), out


def test_all_writes_one_a2_file_and_bin_per_spool(tmp_path):
    result, out = run_all(tmp_path, [spool(), {**spool(), "id": 13}])
    assert result.returncode == 0
    a2 = sorted(path.name for path in out.glob("*.a2.txt"))
    bins = sorted(path.name for path in out.glob("*.bin"))
    assert a2 == [
        "0012-prusament-petg-petg-pro-123457.a2.txt",
        "0013-prusament-petg-petg-pro-123457.a2.txt",
    ]
    assert bins == [
        "0012-prusament-petg-petg-pro-123457.bin",
        "0013-prusament-petg-petg-pro-123457.bin",
    ]
    content = (out / a2[0]).read_text(encoding="ascii").strip()
    assert content.startswith("A2:04:")
    assert content.count("A2:") == 36
    assert len((out / bins[0]).read_bytes()) == 180
    manifest = (out / "index.tsv").read_text(encoding="utf-8").splitlines()
    assert manifest[0].startswith("spool_id\tfile\t")
    assert len(manifest) == 3


def test_all_skips_archived_unless_asked(tmp_path):
    archived = {**spool(), "id": 13, "archived": True}
    result, out = run_all(tmp_path, [spool(), archived])
    assert result.returncode == 0
    assert len(list(out.glob("*.a2.txt"))) == 1
    assert "Skipped 1 archived spool" in result.stdout

    result, out = run_all(tmp_path, [spool(), archived], "--include-archived")
    assert result.returncode == 0
    assert len(list(out.glob("*.a2.txt"))) == 2


def test_all_keeps_going_after_a_bad_spool_and_exits_nonzero(tmp_path):
    bad = spool()
    bad["id"] = 14
    bad["filament"]["color_hex"] = None
    result, out = run_all(tmp_path, [spool(), bad], check=False)
    assert result.returncode == 1
    assert len(list(out.glob("*.a2.txt"))) == 1
    assert "14" in result.stderr
    assert "no colour" in result.stderr
