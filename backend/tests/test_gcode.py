"""Area 2: G-code stream parser.

Covers M82/M83 mode handling, G92 E resets, retraction exclusion, ;LAYER:/
Z-change layer detection, GcodeSummary math (layer_at_progress,
expected_extrusion_fraction, filament_length_m) and chunk-safe
parse_gcode_file().
"""
import pytest

from app.monitoring.gcode import (
    GcodeStreamParser,
    GcodeSummary,
    parse_gcode_file,
)


def run(lines, **kw) -> GcodeSummary:
    p = GcodeStreamParser(**kw)
    for ln in lines:
        p.feed_line(ln)
    return p.summary()


def feed(lines, **kw) -> GcodeStreamParser:
    p = GcodeStreamParser(**kw)
    p.feed("\n".join(lines))
    return p


class TestAbsoluteExtrusion:
    def test_extrusion_counts_xy_distance(self):
        # extrusion is measured as XY path length of moves with positive E delta
        s = run(["G1 X10 E1", "G1 Y10 E2"])
        assert s.total_extrusion_mm == pytest.approx(20.0)  # 10 + 10
        assert s.total_retracts == 0

    def test_e_delta_zero_move_is_travel(self):
        s = run(["G1 X50"])  # no E -> travel
        assert s.total_travel_mm == pytest.approx(50.0)
        assert s.total_extrusion_mm == pytest.approx(0.0)

    def test_absolute_e_delta_computed_against_previous(self):
        # E goes 0 -> 5 -> 4.5: second move has negative delta in place => retract
        s = run(["G1 X10 E5", "G1 E4.5"])
        assert s.total_retracts == 1
        assert s.total_extrusion_mm == pytest.approx(10.0)

    def test_lowercase_codes_tolerated(self):
        s = run(["g1 x10 e1"])
        assert s.total_extrusion_mm == pytest.approx(10.0)

    def test_inline_comments_stripped(self):
        s = run(["G1 X10 E1 ; wall", "G1 Y5 E2 ; another"])
        assert s.total_extrusion_mm == pytest.approx(15.0)

    def test_malformed_lines_skipped(self):
        s = run(["", "   ", "GARBAGE", "G1", "G1 X", "G1 X10 Eabc", "M105",
                "G1 X20 E1"])
        assert s.total_extrusion_mm == pytest.approx(10.0)
        assert s.has_errors is False  # tolerance by design


class TestRelativeExtrusion:
    def test_m83_switches_to_relative(self):
        s = run(["M83", "G1 X10 E5", "G1 Y10 E5"])
        assert s.absolute_extrusion is False
        # each move extrudes its own 5mm of E; counted by XY distance
        assert s.total_extrusion_mm == pytest.approx(20.0)

    def test_m83_relative_e_only_move_not_a_retraction_when_positive(self):
        s = run(["M83", "G1 E-0.8", "G1 E0.5"])
        assert s.total_retracts == 1  # only the negative one
        assert s.absolute_extrusion is False

    def test_m82_back_to_absolute(self):
        p = feed(["M83", "G1 X5 E1", "M82", "G1 X5 E2"])
        assert p.absolute is True
        # absolute: e was 1, target 2 -> delta +1, in place -> no retract, no extrusion
        assert p.total_retracts == 0
        assert p.total_extrusion == pytest.approx(5.0)


class TestG92:
    def test_g92_e_reset_prevents_false_retraction(self):
        # AFC/multi-extruder pattern: after G92 E0, a small positive E-only move
        # must NOT be mistaken for a retraction against the old absolute E.
        s = run(["G1 X10 E5", "G92 E0", "G1 E4"])
        assert s.total_retracts == 0
        assert s.total_extrusion_mm == pytest.approx(10.0)

    def test_without_reset_the_same_move_is_a_retraction(self):
        s = run(["G1 X10 E5", "G1 E4"])  # delta = -1 in place
        assert s.total_retracts == 1

    def test_g92_resets_coordinates(self):
        p = feed(["G1 X10 Y20", "G92 X0 Y0", "G1 X10"])
        # first move 22.36mm; after reset the second move is 10mm (not 20mm)
        assert p.total_travel == pytest.approx(10.0 + (10 ** 2 + 20 ** 2) ** 0.5)


class TestRetractions:
    def test_pure_retraction_excluded_from_extrusion(self):
        s = run(["G1 X10 E1", "G1 E0.2", "G1 X20 E1.8"])
        assert s.total_retracts == 1
        assert s.total_extrusion_mm == pytest.approx(20.0)  # retraction adds nothing

    def test_retraction_counted_per_event(self):
        # absolute E: each retract must actually decrease E vs. the previous value
        lines = []
        for _ in range(5):
            lines += ["G1 E5", "G1 E4.2"]
        s = run(lines)
        assert s.total_retracts == 5

    def test_positive_in_place_extrusion_is_not_retraction(self):
        s = run(["G1 X10 E5", "G1 E6"])  # +1 in place
        assert s.total_retracts == 0

    def test_retraction_layer_summary(self):
        s = run([";LAYER:1", "G1 Z0.2", "G1 X10 E1", "G1 E0.4", "G1 X20 E1.6"])
        assert sum(l.retract_count for l in s.layers) == 1


class TestLayerDetection:
    def test_layer_comment_sets_current_layer(self):
        s = run([";LAYER:2", "G1 Z0.4", "G1 X10 E1"])
        # Z change on the G1 Z0.4 line increments the layer comment value
        layers = {l.index: l for l in s.layers}
        assert 2 in layers or 3 in layers
        extruded = [l for l in s.layers if l.extrusion_mm > 0]
        assert len(extruded) == 1

    def test_layer_comment_with_spaces_and_case(self):
        s = run(["; layer: 3", "G1 Z0.6", "G1 X10 E1"])
        idxs = [l.index for l in s.layers if l.extrusion_mm > 0]
        assert idxs and idxs[0] >= 3

    def test_z_change_implicitly_increments_layer(self):
        s = run([
            "G1 Z0.2",          # first Z: sets baseline, no increment
            "G1 X10 E1",        # layer 0 extrusion (10mm move)
            "G1 Z0.4",          # Z change -> implicit layer 1
            "G1 X20 E2",        # extrusion lands on layer 1 (10mm move)
        ])
        assert s.total_layers >= 2
        by_z = {l.z: l.extrusion_mm for l in s.layers}
        assert by_z.get(0.2, 0) == pytest.approx(10.0)
        assert by_z.get(0.4, 0) == pytest.approx(10.0)

    def test_z_change_comment_alone_does_not_increment(self):
        # documented behaviour: a "; Z CHANGE" comment by itself does nothing
        # (only move-line Z changes increment). Pinned here so the behaviour
        # is explicit.
        s1 = run(["G1 Z0.2", "G1 X10 E1"])
        s2 = run(["G1 Z0.2", "; Z CHANGE", "G1 X10 E1"])
        assert s1.total_layers == s2.total_layers

    def test_first_move_does_not_count_as_z_change(self):
        s = run(["G1 Z0.2", "G1 X10 E1"])
        assert s.total_layers == 1  # only the Z-setting layer


class TestSummaryMath:
    def two_layer_summary(self) -> GcodeSummary:
        # NOTE: a Z change on a move line implicitly increments the layer, so
        # the second batch relies on the Z hop (no ;LAYER comment) to avoid
        # double-incrementing past the intended index.
        return run([
            ";LAYER:1", "G1 Z0.2", "G1 X10 E1", "G1 Y10 E2",    # 20mm on layer 1
            "G1 Z0.4", "G1 X20 E3", "G1 Y20 E4",                # 20mm on layer 2
        ])

    def test_filament_length_m(self):
        s = self.two_layer_summary()
        assert s.total_extrusion_mm == pytest.approx(40.0)
        assert s.filament_length_m == pytest.approx(0.04)

    def test_filament_volume_mm3(self):
        s = self.two_layer_summary()
        r = 1.75 / 2
        assert s.filament_volume_mm3 == pytest.approx(3.141592653589793 * r * r * 40.0)

    def test_layer_at_progress_extrusion_weighted(self):
        s = self.two_layer_summary()
        assert s.layer_at_progress(0) == 1
        assert s.layer_at_progress(50) == 1   # acc >= target at end of layer 1
        assert s.layer_at_progress(51) == 2
        assert s.layer_at_progress(100) == 2

    def test_layer_at_progress_clamps_out_of_range(self):
        s = self.two_layer_summary()
        assert s.layer_at_progress(-50) == 1
        assert s.layer_at_progress(500) == 2

    def test_layer_at_progress_empty_summary(self):
        assert GcodeSummary().layer_at_progress(50) is None

    def test_expected_extrusion_fraction(self):
        s = self.two_layer_summary()
        assert s.expected_extrusion_fraction(1) == pytest.approx(0.5)
        assert s.expected_extrusion_fraction(2) == pytest.approx(1.0)

    def test_expected_extrusion_fraction_unknown_layer(self):
        s = self.two_layer_summary()
        assert s.expected_extrusion_fraction(99) is None

    def test_expected_extrusion_fraction_empty(self):
        assert GcodeSummary().expected_extrusion_fraction(1) is None

    def test_skewed_layers_weighted_correctly(self):
        s = run([
            ";LAYER:1", "G1 Z0.2", "G1 X90 E1",   # 90mm
            "G1 Z0.4", "G1 X100 E2",              # 10mm (Z hop -> layer 2)
        ])
        assert s.expected_extrusion_fraction(1) == pytest.approx(0.9)
        assert s.layer_at_progress(80) == 1
        assert s.layer_at_progress(95) == 2


class TestParseGcodeFile:
    GCODE = (
        ";LAYER:1\n"
        "G28\n"
        "G1 Z0.2 F1200\n"
        "G1 X10 E1 F1500\n"
        "G1 Y10 E2\n"
        ";LAYER:2\n"
        "G1 Z0.4\n"
        "G1 X20 E1\n"
        "G1 Y20 E2\n"
        "; end of file\n"
    )

    def test_full_parse(self, tmp_path):
        f = tmp_path / "model.gcode"
        f.write_text(self.GCODE)
        s = parse_gcode_file(f)
        assert s.total_extrusion_mm == pytest.approx(40.0)
        assert s.total_layers >= 2
        assert s.filament_length_m == pytest.approx(0.04)

    def test_chunked_parse_identical_to_full_parse(self, tmp_path):
        """parse_gcode_file must carry partial lines across chunk boundaries."""
        f = tmp_path / "model.gcode"
        f.write_text(self.GCODE)
        whole = parse_gcode_file(f)
        for chunk in (1, 3, 7, 13, 64):
            part = parse_gcode_file(f, chunk_size=chunk)
            assert part.total_extrusion_mm == pytest.approx(whole.total_extrusion_mm)
            assert part.total_travel_mm == pytest.approx(whole.total_travel_mm)
            assert part.total_retracts == whole.total_retracts
            assert part.total_layers == whole.total_layers

    def test_file_without_trailing_newline(self, tmp_path):
        f = tmp_path / "tail.gcode"
        f.write_text("G1 X10 E1")  # no newline at all
        s = parse_gcode_file(f, chunk_size=4)
        assert s.total_extrusion_mm == pytest.approx(10.0)

    def test_empty_file(self, tmp_path):
        f = tmp_path / "empty.gcode"
        f.write_text("")
        s = parse_gcode_file(f)
        assert s.total_layers == 0
        assert s.total_extrusion_mm == 0.0
        assert s.layer_at_progress(50) is None

    def test_crlf_line_endings(self, tmp_path):
        f = tmp_path / "crlf.gcode"
        f.write_text("G1 X10 E1\r\nG1 Y10 E2\r\n")
        s = parse_gcode_file(f, chunk_size=5)
        assert s.total_extrusion_mm == pytest.approx(20.0)