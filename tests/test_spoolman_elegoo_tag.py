"""The Spoolman -> Elegoo Canvas tag image builder (scripts/spoolman_elegoo_tag.py)."""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.spoolman_elegoo_tag as tag_script
from scripts.spoolman_elegoo_tag import (
    DEFAULT_TEMPS,
    SUBTYPE_CODES,
    TagError,
    a2_commands,
    build_image,
    copy_to_clipboard,
    fetch_filament_fields,
    fetch_spool_fields,
    mark_spool_tagged,
    mark_spool_untagged,
    newest_first,
    pick_material,
    require_tag_field,
    resolve_profile,
    spool_has_tag,
    spool_summary,
    tag_slug,
    tagged_spool_for,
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


def test_elegoo_plain_pla_is_ambiguous_not_guessed():
    item = spool(material="PLA", name="Green", vendor={"name": "Elegoo"},
                 color_hex="0FA860")
    assert pick_material(item)[:2] == ("PLA", "PLA")
    profile = resolve_profile(item)
    assert profile.ambiguous
    assert profile.subtype == "PLA"
    assert profile.source == "base"
    with pytest.raises(tag_script.AmbiguousProfile, match="elegoo_subtype"):
        build_image(item, when=date(2026, 12, 13))


def test_non_elegoo_plain_pla_is_not_ambiguous():
    item = spool(material="PLA", name="Green")
    profile = resolve_profile(item)
    assert not profile.ambiguous
    assert profile.subtype == "PLA"
    image = build_image(item, when=date(2026, 1, 1))
    assert image[0x4C:0x4E] == SUBTYPE_CODES["PLA"].to_bytes(2, "big")


def test_elegoo_pla_matte_from_the_name_is_not_ambiguous():
    item = spool(material="PLA", name="Matte White", vendor={"name": "Elegoo"})
    profile = resolve_profile(item)
    assert not profile.ambiguous
    assert profile.subtype == "PLA MATTE"
    assert profile.source == "name"


def test_explicit_elegoo_subtype_wins_over_the_name():
    item = spool(material="PLA", name="Green", vendor={"name": "Elegoo"})
    item["filament"]["extra"] = {"elegoo_subtype": json.dumps("PLA MATTE")}
    profile = resolve_profile(item)
    assert not profile.ambiguous
    assert profile.subtype == "PLA MATTE"
    assert profile.source == "extra"


def test_explicit_elegoo_subtype_on_the_spool():
    item = spool(material="PLA", name="Green", vendor={"name": "Elegoo"})
    item["extra"] = {"elegoo_subtype": json.dumps("PLA BASIC")}
    profile = resolve_profile(item)
    assert profile.subtype == "PLA BASIC"
    assert profile.source == "extra"


def test_explicit_elegoo_subtype_can_supply_the_base_when_the_name_cannot():
    item = spool(material="Unobtainium", name="Green", vendor={"name": "Elegoo"})
    item["filament"]["extra"] = {"elegoo_subtype": json.dumps("PLA BASIC")}
    profile = resolve_profile(item)
    assert (profile.base, profile.subtype) == ("PLA", "PLA BASIC")


def test_explicit_elegoo_subtype_must_match_the_spoolman_material():
    item = spool(material="PETG", name="Green", vendor={"name": "Elegoo"})
    item["filament"]["extra"] = {"elegoo_subtype": json.dumps("PLA BASIC")}
    with pytest.raises(TagError, match="does not belong"):
        resolve_profile(item)


def test_unknown_elegoo_subtype_is_an_error():
    item = spool(material="PLA", name="Green", vendor={"name": "Elegoo"})
    item["filament"]["extra"] = {"elegoo_subtype": json.dumps("PLA UNOBTAINIUM")}
    with pytest.raises(TagError, match="Unknown Elegoo subtype"):
        resolve_profile(item)


def test_cli_material_and_subtype_win_over_the_extras():
    item = spool(material="PLA", name="Green", vendor={"name": "Elegoo"})
    item["filament"]["extra"] = {"elegoo_subtype": json.dumps("PLA BASIC")}
    profile = resolve_profile(item, "PLA", "PLA MATTE")
    assert profile.subtype == "PLA MATTE"
    assert profile.source == "cli"


def test_cli_material_works_when_the_spoolman_name_is_unsupported():
    item = spool(material="Unobtainium", name="Green")
    profile = resolve_profile(item, "PLA", None)
    assert (profile.base, profile.subtype) == ("PLA", "PLA")


def test_elegoo_pla_basic_image_uses_the_basic_subtype_code():
    item = spool(material="PLA", name="Green", vendor={"name": "Elegoo"},
                 color_hex="0FA860")
    item["filament"]["extra"] = {"elegoo_subtype": json.dumps("PLA BASIC")}
    image = build_image(item, when=date(2026, 12, 13))
    assert image[0x4C:0x4E] == SUBTYPE_CODES["PLA BASIC"].to_bytes(2, "big")
    assert image[0x50:0x53] == bytes.fromhex("0FA860")


def test_json_encoded_temperatures_are_decoded():
    item = spool()
    item["filament"]["extra"] = {"elegoo_min_temp": "235", "elegoo_max_temp": "255"}
    image = build_image(item, when=date(2026, 1, 1))
    assert image[0x54:0x56] == (235).to_bytes(2, "big")
    assert image[0x56:0x58] == (255).to_bytes(2, "big")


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
    assert "\x1b[" not in "\n".join(manifest)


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


def test_all_reports_an_ambiguous_elegoo_profile_and_writes_nothing(tmp_path):
    result, out = run_all(tmp_path, [elegoo_pla_green(9)], check=False)
    assert result.returncode == 1
    assert "elegoo_subtype" in result.stderr
    assert "PLA BASIC" in result.stderr
    assert not list(out.glob("*.a2.txt"))


def test_all_url_only_does_not_need_a_subtype_for_an_ambiguous_elegoo(tmp_path):
    result, out = run_all(
        tmp_path, [elegoo_pla_green(9)], "--url-only",
        "--url-base", "http://192.0.2.10:7912",
    )
    assert result.returncode == 0
    a2 = next(out.glob("*.a2.txt")).read_text(encoding="ascii")
    assert a2.count("A2:") == 12


# --- interactive spool tagging -------------------------------------------------


def spool_entry(spool_id, *, filament_id=7, registered="2026-12-01T10:00:00Z",
                tagged=False, source=None, archived=False, **filament):
    item = spool(**filament)
    item["id"] = spool_id
    item["registered"] = registered
    item["archived"] = archived
    item["filament"]["id"] = filament_id
    extra = {"has_nfc_tag": json.dumps(True)}
    if source:
        extra["nfc_tag_source"] = json.dumps(source)
    item["extra"] = extra if tagged else {}
    return item


def elegoo_pla_green(spool_id=9, **kwargs):
    item = spool_entry(spool_id, **kwargs)
    item["filament"].update({
        "vendor": {"name": "Elegoo"},
        "material": "PLA",
        "name": "Green",
        "color_hex": "0FA860",
    })
    return item


def interactive_args(**overrides):
    values = {
        "spoolman": "http://spoolman.local:7912",
        "url_base": "http://spoolman.local:7912",
        "include_archived": False,
        "url_only": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def scripted_answers(answers):
    remaining = iter(answers)

    def ask(prompt):
        return next(remaining)

    return ask


def test_url_only_covers_the_ndef_pages_and_leaves_the_filament_block_alone():
    image = build_image(spool(), url="http://spoolman.local:7912/spool/show/12")
    commands = a2_commands(image, url_only=True)
    assert len(commands) == 12
    assert commands[0].startswith("A2:04:")
    assert commands[-1].startswith("A2:0F:")  # page 15 decimal
    assert image[0x40] == 0x36  # page 16 and up stay out of the write list


def test_spool_tag_marker_reads_the_extra_boolean():
    assert spool_has_tag(spool_entry(12, tagged=True, source="factory"))
    assert not spool_has_tag(spool_entry(12))
    assert not spool_has_tag({**spool_entry(12), "extra": None})
    # Spoolman's wire shape is a JSON-encoded string; "false" is not truthy.
    assert spool_has_tag({**spool_entry(12), "extra": {"has_nfc_tag": "true"}})
    assert not spool_has_tag({**spool_entry(12), "extra": {"has_nfc_tag": "false"}})
    assert spool_has_tag({**spool_entry(12), "extra": {"has_nfc_tag": True}})


def test_a_spool_is_skipped_when_the_same_filament_already_has_a_tag():
    tagged = spool_entry(12, tagged=True)
    replacement = spool_entry(13)
    other_filament = spool_entry(14, filament_id=8)
    spools = [tagged, replacement, other_filament]

    assert tagged_spool_for(spools, replacement)["id"] == 12
    assert tagged_spool_for(spools, other_filament) is None
    assert tagged_spool_for(spools, tagged) is None


def test_newest_registered_spool_comes_first():
    older = spool_entry(12, registered="2026-11-01T10:00:00Z")
    newer = spool_entry(13, registered="2026-12-01T10:00:00Z")
    no_date = spool_entry(14, registered=None)

    assert [item["id"] for item in newest_first([older, no_date, newer])] == [13, 12, 14]


def test_spoolman_extra_fields_are_fetched_and_has_nfc_tag_is_required(monkeypatch):
    def fake_request(url, *, auth, method="GET", body=None, timeout=10):
        assert url == "http://spoolman.local:7912/api/v1/field/spool"
        assert method == "GET"
        return 200, json.dumps([
            {"key": "has_nfc_tag", "field_type": "boolean"},
            {"key": "nfc_tag_source", "field_type": "choice"},
        ]).encode()

    monkeypatch.setattr(tag_script, "_request", fake_request)
    fields = fetch_spool_fields("http://spoolman.local:7912", None)
    assert fields == {"has_nfc_tag", "nfc_tag_source"}
    require_tag_field(fields)
    with pytest.raises(TagError, match="has_nfc_tag"):
        require_tag_field({"something_else"})


def test_filament_extra_fields_use_the_filament_endpoint(monkeypatch):
    def fake_request(url, *, auth, method="GET", body=None, timeout=10):
        assert url == "http://spoolman.local:7912/api/v1/field/filament"
        return 200, json.dumps([{"key": "elegoo_subtype"}]).encode()

    monkeypatch.setattr(tag_script, "_request", fake_request)
    assert fetch_filament_fields("http://spoolman.local:7912", None) == {
        "elegoo_subtype"
    }


def test_patching_a_filament_extra_uses_the_filament_route(monkeypatch):
    seen = {}

    def fake_request(url, *, auth, method="GET", body=None, timeout=10):
        seen.update(url=url, method=method, body=body)
        return 200, b"{}"

    monkeypatch.setattr(tag_script, "_request", fake_request)
    tag_script.patch_filament_extra(
        "http://spoolman.local:7912", 7,
        {"elegoo_subtype": json.dumps("PLA BASIC")}, None,
    )
    assert seen["url"] == "http://spoolman.local:7912/api/v1/filament/7"
    assert seen["method"] == "PATCH"
    assert json.loads(seen["body"]) == {
        "extra": {"elegoo_subtype": json.dumps("PLA BASIC")}
    }


def test_marking_a_tag_patches_only_the_defined_extra_fields(monkeypatch):
    seen = {}

    def fake_request(url, *, auth, method="GET", body=None, timeout=10):
        seen.update(url=url, method=method, body=body)
        return 200, b"{}"

    monkeypatch.setattr(tag_script, "_request", fake_request)
    mark_spool_tagged(
        "http://spoolman.local:7912", 12, "written",
        {"has_nfc_tag", "nfc_tag_source"}, None, when="2026-12-13T12:00:00Z",
    )
    assert seen["url"] == "http://spoolman.local:7912/api/v1/spool/12"
    assert seen["method"] == "PATCH"
    assert json.loads(seen["body"]) == {
        "extra": {
            "has_nfc_tag": "true",
            "nfc_tag_source": json.dumps("written"),
        }
    }

    mark_spool_untagged("http://spoolman.local:7912", 12, None)
    assert json.loads(seen["body"]) == {"extra": {"has_nfc_tag": "false"}}


def test_marking_a_tag_includes_the_timestamp_when_the_field_exists(monkeypatch):
    seen = {}

    def fake_request(url, *, auth, method="GET", body=None, timeout=10):
        seen["body"] = body
        return 200, b"{}"

    monkeypatch.setattr(tag_script, "_request", fake_request)
    mark_spool_tagged(
        "http://spoolman.local:7912", 12, "factory",
        {"has_nfc_tag", "nfc_tag_written_at"}, None, when="2026-12-13T12:00:00Z",
    )
    assert json.loads(seen["body"])["extra"] == {
        "has_nfc_tag": "true",
        "nfc_tag_written_at": json.dumps("2026-12-13T12:00:00Z"),
    }


def test_clipboard_uses_pbcopy_on_macos(monkeypatch):
    calls = []
    monkeypatch.setattr(tag_script.sys, "platform", "darwin")
    monkeypatch.setattr(
        tag_script.shutil, "which",
        lambda name: "/usr/bin/pbcopy" if name == "pbcopy" else None,
    )
    monkeypatch.setattr(
        tag_script.subprocess, "run",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )
    assert copy_to_clipboard("A2:04:00000000") == "pbcopy"
    assert calls[0][0] == ["pbcopy"]
    assert calls[0][1]["input"] == "A2:04:00000000"


def test_clipboard_falls_back_to_xsel_on_linux(monkeypatch):
    calls = []
    monkeypatch.setattr(tag_script.sys, "platform", "linux")
    monkeypatch.setattr(tag_script.os, "name", "posix")
    monkeypatch.setattr(
        tag_script.shutil, "which",
        lambda name: "/usr/bin/xsel" if name == "xsel" else None,
    )
    monkeypatch.setattr(
        tag_script.subprocess, "run",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )
    assert copy_to_clipboard("A2:04:00000000") == "xsel --clipboard --input"
    assert calls[0][0] == ["xsel", "--clipboard", "--input"]


def test_clipboard_without_a_tool_returns_none(monkeypatch):
    monkeypatch.setattr(tag_script.sys, "platform", "linux")
    monkeypatch.setattr(tag_script.shutil, "which", lambda name: None)
    assert copy_to_clipboard("A2:04:00000000") is None


def _run_interactive(monkeypatch, spools, answers, *, fields=None,
                     filament_fields=None, url_only=False, colors=None,
                     **arg_overrides):
    said, copied, marked, untagged, saved = [], [], [], [], []

    monkeypatch.setattr(tag_script, "fetch_spools", lambda base, auth: spools)
    monkeypatch.setattr(
        tag_script, "fetch_spool_fields",
        lambda base, auth: (
            {"has_nfc_tag", "nfc_tag_source", "nfc_tag_written_at"}
            if fields is None else fields
        ),
    )
    monkeypatch.setattr(
        tag_script, "fetch_filament_fields",
        lambda base, auth: {"elegoo_subtype"} if filament_fields is None else filament_fields,
    )
    monkeypatch.setattr(
        tag_script, "mark_spool_tagged",
        lambda base, spool_id, source, keys, auth, **kw:
            marked.append((spool_id, source)),
    )
    monkeypatch.setattr(
        tag_script, "mark_spool_untagged",
        lambda base, spool_id, auth: untagged.append(spool_id),
    )
    monkeypatch.setattr(
        tag_script, "patch_filament_extra",
        lambda base, filament_id, extra, auth:
            saved.append((filament_id, extra)),
    )

    def copy(text):
        copied.append(text)
        return "test-clipboard"

    result = tag_script.interactive(
        interactive_args(url_only=url_only, **arg_overrides), None,
        ask=scripted_answers(answers), say=said.append, copy=copy, colors=colors,
    )
    return result, said, copied, marked, untagged, saved


def test_interactive_copies_the_full_commands_and_marks_the_spool(monkeypatch):
    spools = [spool_entry(12)]
    result, said, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["12", "b", "y", "y", "q"]
    )
    assert result == 0
    assert len(copied) == 1
    assert copied[0].count("A2:") == 36
    assert marked == [(12, "written")]
    assert any("now marked as tagged" in line for line in said)


def test_interactive_enter_accepts_the_write_and_success_prompts(monkeypatch):
    spools = [spool_entry(12)]
    _, _, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["12", "b", "", "", "q"]
    )
    assert len(copied) == 1
    assert copied[0].count("A2:") == 36
    assert marked == [(12, "written")]


def test_interactive_url_only_skips_the_tag_kind_question(monkeypatch):
    spools = [spool_entry(12)]
    _, said, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["12", "y", "y", "q"], url_only=True
    )
    assert copied[0].count("A2:") == 12
    assert marked == [(12, "factory")]
    assert any("factory block 16-39 untouched" in line for line in said)


def test_interactive_shows_tag_on_the_spools_filament_and_does_not_offer_it(monkeypatch):
    spools = [spool_entry(12, tagged=True, source="factory"), spool_entry(13)]
    _, said, copied, marked, _, _ = _run_interactive(monkeypatch, spools, ["13", "q"])
    assert copied == [] and marked == []
    assert any("tag on #12" in line for line in said)
    assert any("already has a tag on #12" in line for line in said)


def test_interactive_no_at_the_confirm_returns_to_the_menu(monkeypatch):
    spools = [spool_entry(12)]
    _, said, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["12", "b", "n", "q"]
    )
    assert copied == [] and marked == []
    assert any("Skipped." in line for line in said)


def test_interactive_write_failure_does_not_mark_the_spool(monkeypatch):
    spools = [spool_entry(12)]
    _, said, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["12", "b", "y", "n", "q"]
    )
    assert len(copied) == 1
    assert marked == []
    assert any("No marker written" in line for line in said)


def test_interactive_asks_for_an_ambiguous_elegoo_profile_and_saves_it(monkeypatch):
    spools = [elegoo_pla_green(9)]
    _, said, copied, marked, _, saved = _run_interactive(
        monkeypatch, spools, ["9", "b", "y", "y", "y", "y", "q"]
    )
    assert len(copied) == 1 and copied[0].count("A2:") == 36
    assert marked == [(9, "written")]
    assert saved == [(7, {"elegoo_subtype": json.dumps("PLA BASIC")})]
    profile = tag_script.Profile(
        "PLA", "PLA BASIC", tag_script.MATERIAL_CODES["PLA"],
        tag_script.SUBTYPE_CODES["PLA BASIC"], "ambiguous",
    )
    expected = build_image(
        elegoo_pla_green(9), url="http://spoolman.local:7912/spool/show/9",
        profile=profile,
    )
    assert copied[0] == ", ".join(a2_commands(expected))
    assert any("Saved PLA BASIC" in line for line in said)


def test_interactive_can_choose_another_subtype_without_saving_it(monkeypatch):
    spools = [elegoo_pla_green(9)]
    _, said, copied, marked, _, saved = _run_interactive(
        monkeypatch, spools, ["9", "b", "n", "PLA MATTE", "y", "y", "n", "q"]
    )
    assert marked == [(9, "written")]
    assert saved == []
    profile = tag_script.Profile(
        "PLA", "PLA MATTE", tag_script.MATERIAL_CODES["PLA"],
        tag_script.SUBTYPE_CODES["PLA MATTE"], "ambiguous",
    )
    expected = build_image(
        elegoo_pla_green(9), url="http://spoolman.local:7912/spool/show/9",
        profile=profile,
    )
    assert copied[0] == ", ".join(a2_commands(expected))


def test_interactive_url_only_does_not_ask_for_an_ambiguous_profile(monkeypatch):
    spools = [elegoo_pla_green(9)]
    _, _, copied, marked, _, saved = _run_interactive(
        monkeypatch, spools, ["9", "y", "y", "q"], url_only=True
    )
    assert copied[0].count("A2:") == 12
    assert marked == [(9, "factory")]
    assert saved == []


def test_interactive_can_rewrite_an_already_tagged_spool(monkeypatch):
    spools = [elegoo_pla_green(9, tagged=True, source="written")]
    _, _, copied, marked, _, saved = _run_interactive(
        monkeypatch, spools, ["9", "y", "b", "y", "y", "y", "n", "q"]
    )
    assert copied[0].count("A2:") == 36
    assert marked == [(9, "written")]
    assert saved == []


def test_interactive_declining_a_rewrite_returns_to_the_menu(monkeypatch):
    spools = [elegoo_pla_green(9, tagged=True, source="written")]
    _, _, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["9", "n", "q"]
    )
    assert copied == [] and marked == []


def test_interactive_reports_a_missing_filament_field_without_saving(monkeypatch):
    spools = [elegoo_pla_green(9)]
    _, said, _, marked, _, saved = _run_interactive(
        monkeypatch, spools, ["9", "b", "y", "y", "y", "q"],
        filament_fields=set(),
    )
    assert marked == [(9, "written")]
    assert saved == []
    assert any("Not saved" in line for line in said)


def test_interactive_move_rewrites_only_the_url_and_moves_the_marker(monkeypatch):
    spools = [
        spool_entry(12, tagged=True, source="factory"),
        spool_entry(13),
    ]
    _, said, copied, marked, untagged, _ = _run_interactive(
        monkeypatch, spools, ["m", "12", "13", "y", "y", "q"]
    )
    assert len(copied) == 1
    assert copied[0].count("A2:") == 12
    target = spool_entry(13)
    expected = build_image(target, url="http://spoolman.local:7912/spool/show/13")
    assert copied[0] == ", ".join(a2_commands(expected, url_only=True))
    assert marked == [(13, "factory")]
    assert untagged == [12]
    assert any("Moved the tag marker from #12 to #13" in line for line in said)


def test_interactive_enter_accepts_the_url_write_confirmation(monkeypatch):
    spools = [
        spool_entry(12, tagged=True, source="factory"),
        spool_entry(13),
    ]
    _, _, copied, marked, untagged, _ = _run_interactive(
        monkeypatch, spools, ["m", "12", "13", "y", "", "q"]
    )
    assert copied[0].count("A2:") == 12
    assert marked == [(13, "factory")]
    assert untagged == [12]


def test_interactive_requires_a_reachable_url_base(monkeypatch):
    with pytest.raises(TagError, match="url-base"):
        tag_script.interactive(
            interactive_args(url_base=None, spoolman="http://localhost:7912"), None
        )


def test_interactive_defaults_url_base_to_spoolman(monkeypatch):
    spools = [spool_entry(12)]
    _, _, copied, marked, _, _ = _run_interactive(
        monkeypatch, spools, ["12", "b", "y", "y", "q"],
        url_base=None, spoolman="http://192.0.2.10:7912",
    )
    expected = build_image(spool_entry(12), url="http://192.0.2.10:7912/spool/show/12")
    assert copied[0] == ", ".join(a2_commands(expected))
    assert marked == [(12, "written")]


def test_loopback_detection():
    for url in (
        "http://localhost:7912", "http://127.0.0.1:7912", "http://127.1.2.3:7912",
        "http://[::1]:7912", "http://spooler.localhost:7912", "http://0.0.0.0:7912",
    ):
        assert tag_script.is_loopback_url(url), url
    for url in ("http://192.0.2.10:7912", "https://spool.example.com", "http://spoolman:7912"):
        assert not tag_script.is_loopback_url(url), url


def test_colour_marker_paints_the_exact_rgb_and_picks_readable_text():
    marker = tag_script.colour_marker((0x12, 0x34, 0x57), colors=True)
    assert marker == "\x1b[48;2;18;52;87m\x1b[38;2;255;255;255m #123457 \x1b[0m"
    assert "\x1b[38;2;0;0;0m" in tag_script.colour_marker((255, 255, 255), colors=True)
    assert "\x1b[38;2;255;255;255m" in tag_script.colour_marker((0, 0, 0), colors=True)
    assert tag_script.colour_marker((0x12, 0x34, 0x57)) == "#123457"
    assert tag_script.colour_marker(None) == ""


def test_spool_line_and_summary_colour_the_spool_rgb():
    item = spool_entry(12)
    line = tag_script.spool_line(item, colors=True)
    assert "\x1b[48;2;18;52;87m" in line
    assert "#123457" in line
    summary = spool_summary(item, build_image(item), colors=True)
    assert "\x1b[48;2;18;52;87m" in summary
    assert "#123457" in spool_summary(item, build_image(item))


def test_colours_enabled_respects_terminal_and_environment(monkeypatch):
    class Tty:
        def isatty(self):
            return True

    class Pipe:
        def isatty(self):
            return False

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    assert tag_script.colours_enabled(Tty())
    assert not tag_script.colours_enabled(Pipe())

    monkeypatch.setenv("NO_COLOR", "")
    assert not tag_script.colours_enabled(Tty())

    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert tag_script.colours_enabled(Pipe())
    monkeypatch.setenv("FORCE_COLOR", "false")
    assert not tag_script.colours_enabled(Tty())

    monkeypatch.delenv("FORCE_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert not tag_script.colours_enabled(Tty())


def test_interactive_can_force_colour(monkeypatch):
    spools = [spool_entry(12, tagged=True, source="factory"), spool_entry(13)]
    _, said, _, _, _, _ = _run_interactive(monkeypatch, spools, ["q"], colors=True)
    assert any("\x1b[48;2;" in line for line in said)
    assert any("\x1b[32m" in line for line in said)  # a tagged spool
    assert any("\x1b[33m" in line for line in said)  # tag on #12


def test_interactive_requires_the_has_nfc_tag_extra_field(monkeypatch):
    monkeypatch.setattr(tag_script, "fetch_spools", lambda base, auth: [spool_entry(12)])
    monkeypatch.setattr(
        tag_script, "fetch_spool_fields", lambda base, auth: {"nfc_tag_source"}
    )
    with pytest.raises(TagError, match="has_nfc_tag"):
        tag_script.interactive(interactive_args(), None)


def test_url_only_needs_a_url(monkeypatch, tmp_path):
    source = tmp_path / "spool.json"
    source.write_text(json.dumps(spool()), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--plain",
         "--url-only"],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "--url-base" in result.stderr


def test_url_only_plain_prints_twelve_commands(tmp_path):
    source = tmp_path / "spool.json"
    source.write_text(json.dumps(spool()), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--plain",
         "--url-only", "--url-base", "http://192.0.2.10:7912", "--a2-oneline"],
        capture_output=True, text=True, check=True, cwd=tmp_path,
    )
    assert result.stdout.strip().count("A2:") == 12
    assert result.stdout.strip().startswith("A2:04:")
    assert "A2:0F:" in result.stdout


def test_url_only_defaults_the_url_to_spoolman(tmp_path):
    source = tmp_path / "spool.json"
    source.write_text(json.dumps(spool()), encoding="utf-8")
    out = tmp_path / "out"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--url-only",
         "--spoolman", "http://192.0.2.10:7912", "--out-dir", str(out)],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    image = (out / "elegoo-tag-spool-12-url.bin").read_bytes()
    assert b"192.0.2.10:7912/spool/show/12" in image


def test_single_spool_reports_an_ambiguous_elegoo_profile(tmp_path):
    source = tmp_path / "spool.json"
    source.write_text(json.dumps(elegoo_pla_green(9)), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--plain"],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "elegoo_subtype" in result.stderr
    assert "PLA BASIC" in result.stderr


def test_url_only_single_spool_does_not_need_an_ambiguous_subtype(tmp_path):
    source = tmp_path / "spool.json"
    source.write_text(json.dumps(elegoo_pla_green(9)), encoding="utf-8")
    out = tmp_path / "out"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from-json", str(source), "--url-only",
         "--spoolman", "http://192.0.2.10:7912", "--out-dir", str(out)],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    image = (out / "elegoo-tag-spool-9-url.bin").read_bytes()
    assert b"192.0.2.10:7912/spool/show/9" in image


def test_an_explicit_url_base_wins_over_a_loopback_spoolman():
    args = interactive_args(
        url_base="http://192.0.2.10:7912", spoolman="http://localhost:7912"
    )
    assert tag_script.phone_url_base(args) == "http://192.0.2.10:7912"


def test_all_url_only_names_the_files_and_writes_only_the_ndef_pages(tmp_path):
    result, out = run_all(
        tmp_path, [spool()], "--url-only", "--url-base", "http://192.0.2.10:7912"
    )
    assert result.returncode == 0
    a2 = (out / "0012-prusament-petg-petg-pro-123457-url.a2.txt").read_text(
        encoding="ascii"
    )
    assert a2.count("A2:") == 12


def test_interactive_cannot_be_combined_with_the_batch_mode(tmp_path):
    source = tmp_path / "spools.json"
    source.write_text(json.dumps([spool()]), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--interactive", "--all",
         "--url-base", "http://192.0.2.10:7912"],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "--interactive cannot be combined" in result.stderr
