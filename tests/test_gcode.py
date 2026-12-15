"""G-code metadata: parse slicer comment lines, cache by filename + sha256."""

import gcode

SAMPLE_TAIL = b"""G1 X10 Y10
; some print move
; filament used [mm] = 1234.5
; filament used [g] = 12.3
; filament_type = PLA
; filament_colour = #FFFFFF
; printer_model = centauri carbon 2
; estimated printing time (normal mode) = 1h 23m 45s
"""


def test_parse_gcode_meta_reads_known_keys():
    meta = gcode.parse_gcode_meta(b"", SAMPLE_TAIL)
    assert meta["filament_used_mm"] == 1234.5
    assert meta["filament_used_g"] == 12.3
    assert meta["filament_type"] == "PLA"
    assert meta["filament_colour"] == "#FFFFFF"
    assert meta["printer_model"] == "centauri carbon 2"
    assert meta["estimated_time"] == "1h 23m 45s"


def test_parse_gcode_meta_missing_keys_gives_partial_result():
    meta = gcode.parse_gcode_meta(b"; printer_model = cc1\n", b"")
    assert meta == {"printer_model": "cc1"}


def test_parse_gcode_meta_ignores_unrelated_comments_and_non_comment_lines():
    blob = b"G1 X0\n; just a note\n; printer_model = cc2\n"
    assert gcode.parse_gcode_meta(blob, b"") == {"printer_model": "cc2"}


def test_first_value_reduces_a_multimaterial_list():
    assert gcode.first_value({"filament_type": "PLA;PETG"}, "filament_type") == "PLA"
    assert gcode.first_value({}, "filament_type") is None


def test_meta_for_file_reads_head_and_tail_and_caches_by_name_and_hash(tmp_path):
    path = tmp_path / "x.gcode"
    path.write_bytes(b"; printer_model = cc2\n" + b"x" * 1000)
    meta = gcode.meta_for_file(path, "x.gcode")
    assert meta["printer_model"] == "cc2"
    cache = gcode._load_cache()
    assert len(cache) == 1

    # Same content again under the same name: cached, not re-parsed.
    meta2 = gcode.meta_for_file(path, "x.gcode")
    assert meta2 == meta
    assert len(gcode._load_cache()) == 1

    # Different content: a second cache entry, not a collision.
    path.write_bytes(b"; printer_model = cc1\n" + b"y" * 1000)
    meta3 = gcode.meta_for_file(path, "x.gcode")
    assert meta3["printer_model"] == "cc1"
    assert len(gcode._load_cache()) == 2


def test_meta_for_file_handles_a_file_smaller_than_the_head_window(tmp_path):
    path = tmp_path / "small.gcode"
    path.write_bytes(b"; printer_model = cc1\n")
    assert gcode.meta_for_file(path, "small.gcode")["printer_model"] == "cc1"


# ── more figures and the preview picture ─────────────────────────────────────

import base64

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 30
JPG = b"\xff\xd8\xff" + b"\x02" * 30


def _block(tag, w, h, data):
    b64 = base64.b64encode(data).decode()
    body = "\n".join(f"; {b64[i:i + 78]}" for i in range(0, len(b64), 78))
    return f"; {tag} begin {w}x{h} {len(b64)}\n{body}\n; {tag} end\n".encode()


def test_orca_header_and_config_figures():
    head = b"; HEADER_BLOCK_START\n; total layer number: 200\n; max_z_height: 40.00\n; HEADER_BLOCK_END\n"
    tail = b"; layer_height = 0.2\n; nozzle_diameter = 0.4,0.4\n"
    meta = gcode.parse_gcode_meta(head, tail)
    assert meta["layers"] == 200 and meta["max_z"] == 40.0
    assert meta["layer_height"] == 0.2 and meta["nozzle_diameter"] == 0.4


def test_cura_figures():
    meta = gcode.parse_gcode_meta(b";FLAVOR:Marlin\n;TIME:3352\n;Filament used: 9.02m\n;LAYER_COUNT:200\n", b"")
    assert meta["time_s"] == 3352 and meta["filament_used_m"] == 9.02 and meta["layers"] == 200


def test_the_largest_png_or_jpeg_picture_is_taken():
    head = (_block("thumbnail", 48, 48, PNG) + _block("thumbnail_JPG", 300, 300, JPG)
            + _block("thumbnail_QOI", 600, 600, b"qoif....") + b"G28\n")
    assert gcode.extract_thumbnail(head) == ("image/jpeg", JPG)
    assert gcode.extract_thumbnail(_block("thumbnail", 144, 144, PNG)) == ("image/png", PNG)
    assert gcode.extract_thumbnail(_block("png", 96, 96, PNG)) == ("image/png", PNG)   # older Elegoo


def test_no_picture():
    assert gcode.extract_thumbnail(b"; HEADER_BLOCK_START\nG28\n") is None
    assert gcode.extract_thumbnail(_block("thumbnail", 10, 10, b"not a picture")) is None
    assert gcode.extract_thumbnail(b"; thumbnail begin 10x10 8\n; !!!!\n; thumbnail end\n") is None


def test_an_older_cached_parse_is_read_again(tmp_path):
    path = tmp_path / "a.gcode"
    path.write_bytes(b"; total layer number: 12\n")
    key = f"a.gcode:{gcode.file_sha256(path)}"
    gcode._save_cache({key: {"printer_model": "old"}})                    # no version: an older parser's
    assert gcode.meta_for_file(path, "a.gcode") == {"layers": 12, "pauses": [], "time_map": None}
    assert gcode.meta_for_file(path, "a.gcode") == {"layers": 12, "pauses": [], "time_map": None}
    assert "_v" not in gcode.cached_meta("a.gcode")


def test_a_parse_cached_before_the_pause_layer_fix_is_read_again(tmp_path):
    # 7 counted a pause on the layer it was printed in, one too early (#303).
    path = tmp_path / "a.gcode"
    path.write_bytes(b"; total layer number: 12\n")
    key = f"a.gcode:{gcode.file_sha256(path)}"
    gcode._save_cache({key: {"layers": 12, "pauses": [{"layer": 4}], "time_map": None, "_v": 7}})
    assert gcode.meta_for_file(path, "a.gcode")["pauses"] == []


def test_grams_per_filament_and_the_total():
    meta = gcode.parse_gcode_meta(b"", b"; filament used [g] = 40.10, 22.30, 0.00\n; total filament used [g] = 62.40\n")
    assert meta["filament_used_g_tools"] == [40.1, 22.3, 0.0] and meta["filament_used_g"] == 62.4
    only = gcode.parse_gcode_meta(b"", b"; filament used [g] = 12.3\n")       # PrusaSlicer without a total line
    assert only["filament_used_g"] == 12.3 and only["filament_used_g_tools"] == [12.3]
    assert "filament_used_g_tools" not in gcode.parse_gcode_meta(b"", b"; filament used [g] = n/a\n")


PAUSES_SAMPLE = b""";LAYER:0
;Z:0.2
G1 X0 Y0
;LAYER:1
;Z:0.4
;LAYER:2
;Z:0.6
;PAUSE_PRINT
M600
;LAYER:3
;Z:0.8
M0
M400 U1
; machine_pause_gcode = M600
"""


def test_scan_pauses_finds_slicer_pauses_with_their_layer(tmp_path):
    path = tmp_path / "p.gcode"
    path.write_bytes(PAUSES_SAMPLE)
    pauses = gcode.scan_pauses(path)
    assert [p["layer"] for p in pauses] == [2, 3, 3]
    assert pauses[0]["z"] == "0.6" and pauses[0]["line"] == 9
    # "; machine_pause_gcode = M600" is a config comment, not a pause


def test_scan_pauses_ignores_a_file_without_pauses(tmp_path):
    path = tmp_path / "q.gcode"
    path.write_bytes(b";LAYER:0\n;Z:0.2\nG1 X1\n")
    assert gcode.scan_pauses(path) == []


# A Klipper-style OrcaSlicer profile writes `;LAYER:0` once in the header and
# then only `;LAYER_CHANGE` and `;Z:` per layer, so the old parse put every
# pause on layer 0 (#173).
KLIPPER_LAYER_CHANGE_SAMPLE = b""";LAYER:0
; generated by OrcaSlicer 2.5.0
G28
;LAYER_CHANGE
;Z:0.2
G1 X0 Y0
;LAYER_CHANGE
;Z:0.4
;PAUSE_PRINT
M600
;LAYER_CHANGE
;Z:0.6
M0
"""


def test_scan_pauses_counts_layer_changes_when_there_is_no_per_layer_number(tmp_path):
    path = tmp_path / "k.gcode"
    path.write_bytes(KLIPPER_LAYER_CHANGE_SAMPLE)
    pauses = gcode.scan_pauses(path)
    assert [p["layer"] for p in pauses] == [1, 2]


# OrcaSlicer 2.5.0's Centauri Carbon 2 profile (and Elegoo's common one) write
# `;LAYER:{layer_num+1}` in the layer-change G-code: the printer's numbering,
# from 1, after a `;LAYER:0` in the header. A pause set at layer 3 in the
# slicer sits after the third `;LAYER_CHANGE`, below `;LAYER:3` (#303).
CC2_LAYER_SAMPLE = b"""; HEADER_BLOCK_START
; estimated printing time (normal mode) = 4m 0s
; HEADER_BLOCK_END
;LAYER:0
M73 P0 R4
;LAYER_CHANGE
;Z:0.2
M73 L1
;LAYER:1
SET_PRINT_STATS_INFO TOTAL_LAYER=4 CURRENT_LAYER=1
G1 X1 Y1
M73 P25 R3
;LAYER_CHANGE
;Z:0.4
M73 L2
;LAYER:2
SET_PRINT_STATS_INFO TOTAL_LAYER=4 CURRENT_LAYER=2
G1 X2 Y2
M73 P50 R2
;LAYER_CHANGE
;Z:0.6
M73 L3
;LAYER:3
SET_PRINT_STATS_INFO TOTAL_LAYER=4 CURRENT_LAYER=3
;PAUSE_PRINT
M600
G1 X3 Y3
M73 P75 R1
;LAYER_CHANGE
;Z:0.8
M73 L4
;LAYER:4
SET_PRINT_STATS_INFO TOTAL_LAYER=4 CURRENT_LAYER=4
G1 X4 Y4
M73 P100 R0
"""


def test_a_slicers_own_layer_numbers_from_one_give_the_same_layer_as_the_count(tmp_path):
    path = tmp_path / "cc2.gcode"
    path.write_bytes(CC2_LAYER_SAMPLE)
    meta = gcode.scan_file(path)
    pause = meta["pauses"][0]
    assert pause["layer"] == 2 and pause["z"] == "0.6"     # third layer, from 0: the slicer's "layer 3"
    assert len(meta["time_map"]["layer_start_s"]) == 4      # one start per printed layer, not the header's ;LAYER:0


def test_the_layer_change_count_wins_over_a_per_layer_number(tmp_path):
    path = tmp_path / "m.gcode"
    path.write_bytes(b";LAYER:0\n;LAYER_CHANGE\n;LAYER:1\n;LAYER_CHANGE\n;LAYER:2\n;PAUSE_PRINT\nM600\n")
    assert gcode.scan_pauses(path)[0]["layer"] == 1


M73_SAMPLE = b""";LAYER:0
G1 X0 Y0
M73 P0 R10
;LAYER:1
G1 X1 Y1
M73 P25 R7
;LAYER:2
;PAUSE_PRINT
M600
G1 X2 Y2
M73 P50 R5
;LAYER:3
G1 X3 Y3
M73 P100 R0
"""


def test_scan_pauses_records_the_slicers_time_position(tmp_path):
    path = tmp_path / "t.gcode"
    path.write_bytes(M73_SAMPLE)
    pause = gcode.scan_pauses(path)[0]
    assert pause["layer"] == 2
    assert pause["pct"] == 40.0      # between M73 P25 (line 6) and P50 (line 11), pause at line 9


def test_scan_pauses_ignores_a_two_point_m73_map(tmp_path):
    path = tmp_path / "o.gcode"
    path.write_bytes(b";LAYER:0\nM73 P0 R10\n;PAUSE_PRINT\nM600\n;LAYER:1\nM73 P100 R0\n")
    assert gcode.scan_pauses(path)[0].get("pct") is None


def test_meta_for_file_carries_the_pauses(tmp_path):
    path = tmp_path / "p.gcode"
    path.write_bytes(PAUSES_SAMPLE)
    meta = gcode.meta_for_file(path, "p.gcode")
    assert [p["layer"] for p in meta["pauses"]] == [2, 3, 3]
    assert gcode.cached_meta("p.gcode")["pauses"][0]["layer"] == 2
