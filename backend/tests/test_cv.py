"""Area 4: CV analyzer on SYNTHETIC numpy frames.

IMPORTANT — these frames are SYNTHETIC: flat gray backgrounds with geometric
foreground shapes. They exercise the analyzer's *logic* (baseline handling,
frozen-frame hashing, dispersion heuristic, growth ratios, lighting
normalization, ROI/head masking) but they do NOT validate behavior against
real webcam hardware, real lighting, or real printed parts.

Frames are built at the native analysis resolution (WORK_WIDTH=192) so pixel
math is deterministic; ``_to_work_gray`` skips resampling for those.
"""
import hashlib

import numpy as np
import pytest

from app.monitoring.cv import (
    WORK_WIDTH,
    CVAnalyzer,
    Calibration,
)

WORK_H = 144  # 192x144 keeps the 4:3 aspect without resampling

from conftest import patch_cv_clock


def gray_frame(value: int = 40) -> np.ndarray:
    return np.full((WORK_H, WORK_WIDTH, 3), value, np.uint8)


def frame_with_rect(value: int = 220, x: int = 60, y: int = 50, w: int = 40,
                    h: int = 30, bg: int = 40) -> np.ndarray:
    img = np.full((WORK_H, WORK_WIDTH, 3), bg, np.uint8)
    img[y:y + h, x:x + w] = value
    return img


def spaghetti_frame(dot: int = 4, spacing: int = 24, bg: int = 40) -> np.ndarray:
    """Scattered small dots across the whole frame: high span, low fill."""
    img = np.full((WORK_H, WORK_WIDTH, 3), bg, np.uint8)
    for y in range(spacing // 2, WORK_H, spacing):
        for x in range(spacing // 2, WORK_WIDTH, spacing):
            img[y:y + dot, x:x + dot] = 230
    return img


@pytest.fixture
def clock(monkeypatch):
    return patch_cv_clock(monkeypatch, start=5000.0)


@pytest.fixture
def analyzer():
    return CVAnalyzer()


def build_baseline(a: CVAnalyzer, n: int = 5, frame=None) -> bool:
    frame = frame if frame is not None else gray_frame()
    ready = False
    for _ in range(n):
        ready = a.add_baseline_frame(frame)
    return ready


class TestBaseline:
    def test_baseline_requires_five_frames(self, analyzer):
        assert build_baseline(analyzer, 4) is False
        assert analyzer.has_baseline is False
        assert build_baseline(analyzer, 1) is True
        assert analyzer.has_baseline is True

    def test_no_baseline_yields_no_foreground(self, analyzer, clock):
        ass = analyzer.analyze(frame_with_rect())
        assert ass.fg_area is None
        assert any("no visual baseline yet" in n for n in ass.notes)

    def test_reset_baseline(self, analyzer):
        build_baseline(analyzer)
        assert analyzer.has_baseline
        analyzer.reset_baseline()
        assert not analyzer.has_baseline
        assert build_baseline(analyzer, 4) is False

    def test_baseline_is_ema_of_frames(self, analyzer):
        # EMA: 0.8*acc + 0.2*frame -> five identical frames give that frame
        build_baseline(analyzer, 5, gray_frame(100))
        assert analyzer._background.mean() == pytest.approx(100, abs=1.0)


class TestFrozenDetection:
    def test_identical_frames_flag_frozen_after_10s(self, analyzer, clock):
        f = gray_frame(40)
        a1 = analyzer.analyze(f)
        a2 = analyzer.analyze(f)
        a3 = analyzer.analyze(f)  # third identical hash arms _identical_since
        assert a3.frozen is False
        assert a3.signals.get("frozen", 0.0) == 0.0  # frozen_s == 0
        clock.advance(11.0)
        a4 = analyzer.analyze(f)
        assert a4.frozen is True
        assert a4.signals["frozen"] == pytest.approx(11.0 / 30.0)
        assert any("frozen" in n for n in a4.notes)

    def test_frozen_signal_saturates_at_30s(self, analyzer, clock):
        f = gray_frame()
        for _ in range(3):
            analyzer.analyze(f)
        clock.advance(45.0)
        a = analyzer.analyze(f)
        assert a.frozen is True
        assert a.signals["frozen"] == pytest.approx(1.0)

    def test_changing_frames_reset_frozen_state(self, analyzer, clock):
        f = gray_frame()
        for _ in range(3):
            analyzer.analyze(f)
        clock.advance(11.0)
        a = analyzer.analyze(frame_with_rect(x=10))  # different frame
        assert a.frozen is False
        assert "frozen" not in a.signals
        clock.advance(11.0)
        a2 = analyzer.analyze(f)  # identical again, but timer restarted
        assert a2.frozen is False

    def test_frozen_uses_raw_frame_bytes(self, analyzer, clock):
        # different content -> different md5 -> not frozen
        f1 = gray_frame(40)
        f2 = gray_frame(41)
        assert hashlib.md5(f1.tobytes()).hexdigest() != \
            hashlib.md5(f2.tobytes()).hexdigest()
        analyzer.analyze(f1)
        analyzer.analyze(f2)
        analyzer.analyze(f1)
        a = analyzer.analyze(f1)
        assert a.frozen is False


class TestGrowthAndSignals:
    def test_no_growth_signal_when_foreground_static(self, analyzer, clock):
        build_baseline(analyzer)
        f = frame_with_rect(w=40, h=30)
        analyzer.analyze(f, expected_growth_per_s=100.0)  # arms prev_fg
        clock.advance(5.0)
        a = analyzer.analyze(f, expected_growth_per_s=100.0)
        assert a.fg_area and a.fg_area > 0
        assert a.growth_rate == pytest.approx(0.0)
        assert a.signals["no_growth"] == pytest.approx(1.0)

    def test_growth_rate_matches_observed_over_expected(self, analyzer, clock):
        build_baseline(analyzer)
        small = frame_with_rect(w=20, h=20)
        big = frame_with_rect(w=80, h=60)
        a1 = analyzer.analyze(small, expected_growth_per_s=100.0)
        clock.advance(5.0)
        a2 = analyzer.analyze(big, expected_growth_per_s=100.0)
        observed = max(0, a2.fg_area - a1.fg_area) / 5.0
        assert a2.growth_rate == pytest.approx(observed / 100.0)
        if a2.growth_rate >= 1.0:
            assert a2.signals["no_growth"] == pytest.approx(0.0)

    def test_growth_needs_expected_rate(self, analyzer, clock):
        build_baseline(analyzer)
        analyzer.analyze(frame_with_rect(w=20, h=20))
        clock.advance(5.0)
        a = analyzer.analyze(frame_with_rect(w=80, h=60))
        assert a.growth_rate is None  # no expectation -> no rate
        assert "no_growth" not in a.signals

    def test_motion_signal_on_second_frame(self, analyzer, clock):
        build_baseline(analyzer)
        a1 = analyzer.analyze(frame_with_rect(x=10))
        assert a1.motion is None  # first frame: no previous
        clock.advance(1.0)
        a2 = analyzer.analyze(frame_with_rect(x=120))
        assert a2.motion is not None and a2.motion > 0
        assert a2.signals.get("motion", 0) > 0

    def test_spaghetti_dispersion_signal(self, analyzer, clock):
        build_baseline(analyzer)
        a = analyzer.analyze(spaghetti_frame())
        assert a.fg_bbox is not None and a.fg_area > 0
        bx, by, bw, bh = a.fg_bbox
        span = (bw * bh) / (WORK_WIDTH * WORK_H)
        fill = a.fg_area / max(1, bw * bh)
        assert span > 0.5 and fill < 0.12  # precondition of the heuristic
        assert a.signals.get("dispersed", 0) > 0
        assert any("dispersed" in n for n in a.notes)

    def test_compact_print_not_dispersed(self, analyzer, clock):
        build_baseline(analyzer)
        a = analyzer.analyze(frame_with_rect(w=60, h=60))  # one solid block
        assert "dispersed" not in a.signals


class TestLighting:
    def test_lighting_shift_detected_after_baseline(self, analyzer, clock):
        build_baseline(analyzer, 5, gray_frame(100))
        bright = gray_frame(160)  # ratio 1.6 > 1.25
        shift_seen = False
        for _ in range(6):
            a = analyzer.analyze(bright)
            if a.lighting_shift:
                shift_seen = True
                assert a.signals["lighting_shift"] > 0
        assert shift_seen

    def test_no_shift_within_tolerance(self, analyzer, clock):
        build_baseline(analyzer, 5, gray_frame(100))
        for _ in range(6):
            a = analyzer.analyze(gray_frame(110))  # ratio 1.1: inside 0.8..1.25
            assert a.lighting_shift is False

    def test_brightness_normalization_prevents_false_fg(self, analyzer, clock):
        build_baseline(analyzer, 5, gray_frame(100))
        a_dim = analyzer.analyze(gray_frame(100))
        assert a_dim.fg_area == 0 or a_dim.fg_area < 50
        # a uniformly brighter frame must not register as foreground after
        # normalization (this is what the scale factor is for)
        for _ in range(2):
            a_bright = analyzer.analyze(gray_frame(180))
        assert a_bright.fg_area < 500


class TestTemperatureSignals:
    def _printing_state(self, nozzle, nozzle_target, bed, bed_target):
        from conftest import printing_state
        st = printing_state()
        st.temps.nozzle = nozzle
        st.temps.nozzle_target = nozzle_target
        st.temps.bed = bed
        st.temps.bed_target = bed_target
        return st

    def test_cold_nozzle_while_printing(self, analyzer, clock):
        build_baseline(analyzer)
        st = self._printing_state(180, 210, 60, 60)
        a = analyzer.analyze(gray_frame(), state=st)
        assert a.signals["temperature"] == pytest.approx(min(1.0, 30 / 40.0))
        assert any("nozzle well below target" in n for n in a.notes)

    def test_bed_drop_takes_max(self, analyzer, clock):
        build_baseline(analyzer)
        st = self._printing_state(205, 210, 40, 60)
        a = analyzer.analyze(gray_frame(), state=st)
        # nozzle ok (205 >= 210-15), bed 40 < 60-10 -> (60-40)/30
        assert a.signals["temperature"] == pytest.approx(20 / 30.0)
        assert any("bed well below target" in n for n in a.notes)

    def test_no_temperature_signal_when_idle(self, analyzer, clock):
        build_baseline(analyzer)
        st = self._printing_state(180, 210, 40, 60)
        st.print.state = "idle"
        a = analyzer.analyze(gray_frame(), state=st)
        assert "temperature" not in a.signals


class TestCalibrationAndROI:
    def test_no_roi_note(self, analyzer, clock):
        build_baseline(analyzer)
        a = analyzer.analyze(frame_with_rect())
        assert any("no camera calibration/ROI configured" in n for n in a.notes)

    def test_roi_mask_restricts_foreground(self, analyzer, clock):
        build_baseline(analyzer)
        full = analyzer.analyze(frame_with_rect(x=120, y=60, w=50, h=50))
        assert full.fg_area > 0
        analyzer2 = CVAnalyzer(calibration=Calibration(
            roi=[[0.0, 0.0, 0.5, 1.0]]))  # left half only
        build_baseline(analyzer2)
        masked = analyzer2.analyze(frame_with_rect(x=120, y=60, w=50, h=50))
        assert masked.fg_area == 0  # rect lives entirely in the right half

    def test_head_masking_note_without_calibration(self, analyzer, clock):
        from conftest import printing_state
        build_baseline(analyzer)
        st = printing_state()
        a = analyzer.analyze(frame_with_rect(), state=st)
        assert any("head masking unavailable" in n for n in a.notes)

    def test_head_mask_erases_foreground_when_calibrated(self, analyzer, clock):
        build_baseline(analyzer)
        cal = Calibration(scale_x=1.0, scale_y=1.0, offset_x=0.0, offset_y=0.0,
                          head_radius_px=25.0, calibrated=True)
        a_cal = CVAnalyzer(calibration=cal)
        build_baseline(a_cal)
        from conftest import printing_state
        st = printing_state()
        st.position.x = 80.0  # projects to px (80, 50)
        st.position.y = 50.0
        # rect centered exactly on the head position
        rect = frame_with_rect(x=60, y=30, w=40, h=40)
        a_masked = a_cal.analyze(rect, state=st)
        # same baseline, same frame, but NO calibration -> no head mask
        a_plain = CVAnalyzer()
        build_baseline(a_plain)
        a_plain_ass = a_plain.analyze(rect, state=st)
        assert a_masked.fg_area is not None and a_plain_ass.fg_area is not None
        assert a_masked.fg_area < a_plain_ass.fg_area


class TestAssessmentShape:
    def test_to_dict_camel_case(self, analyzer, clock):
        build_baseline(analyzer)
        d = analyzer.analyze(frame_with_rect()).to_dict()
        for key in ("at", "signals", "growthRate", "motion", "frozen",
                    "lightingShift", "fgArea", "fgBbox", "notes"):
            assert key in d

    def test_large_frames_resampled_to_work_width(self, analyzer, clock):
        big = np.full((480, 640, 3), 40, np.uint8)
        big[100:300, 200:400] = 220
        build_baseline(analyzer, 5, big)
        a = analyzer.analyze(big)
        assert a.fg_area is not None
        # working resolution is 192 wide -> fg area bounded by 192*144
        assert a.fg_area <= WORK_WIDTH * WORK_H

    def test_snapshot_debug_image_shape(self, analyzer, clock):
        build_baseline(analyzer)
        img = frame_with_rect()
        out = analyzer.snapshot_debug_image(img)
        assert out.shape == img.shape
        assert out.dtype == np.uint8