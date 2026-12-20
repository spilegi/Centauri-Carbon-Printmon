"""CPU-based OpenCV monitoring.

Design principles (from the V1 spec):
- Ordinary motion and lack of pixel change are NEVER conclusive alone; the
  analyzer emits normalized *signals* (0..1 severity) plus structured notes.
- Print-head masking and bed-movement compensation use a calibration profile
  (mm -> px projection). Without calibration, position-based masking is
  skipped and the limitation is reported.
- Lighting changes are detected (global brightness shift) and compensated
  before foreground/motion math.
- Frozen/stale webcam detection uses consecutive identical-frame hashing.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..logging_setup import get_component_logger
from ..printers.base import PrinterState, PrintState

log = get_component_logger("cv")

WORK_WIDTH = 192  # analysis resolution (CPU-friendly)


@dataclass
class CVAssessment:
    at: float
    signals: dict[str, float] = field(default_factory=dict)
    growth_rate: float | None = None      # observed/expected foreground growth ratio
    motion: float | None = None           # 0..1 normalized motion level
    frozen: bool = False
    lighting_shift: bool = False
    fg_area: int | None = None            # foreground pixels in working resolution
    fg_bbox: list[int] | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "at": self.at,
            "signals": self.signals,
            "growthRate": self.growth_rate,
            "motion": self.motion,
            "frozen": self.frozen,
            "lightingShift": self.lighting_shift,
            "fgArea": self.fg_area,
            "fgBbox": self.fg_bbox,
            "notes": self.notes,
        }


@dataclass
class Calibration:
    """mm -> px projection for the camera view (affine, axis-aligned)."""

    scale_x: float = 0.0     # px per mm
    scale_y: float = 0.0
    offset_x: float = 0.0    # px of bed origin
    offset_y: float = 0.0
    roi: list[list[float]] = field(default_factory=list)   # normalized [x,y,w,h]
    head_radius_px: float = 12.0
    calibrated: bool = False

    def project(self, x_mm: float, y_mm: float) -> tuple[int, int] | None:
        if not self.calibrated or self.scale_x <= 0:
            return None
        return int(self.offset_x + x_mm * self.scale_x), int(self.offset_y + y_mm * self.scale_y)

    def to_dict(self) -> dict:
        return {
            "scaleX": self.scale_x, "scaleY": self.scale_y,
            "offsetX": self.offset_x, "offsetY": self.offset_y,
            "roi": self.roi, "headRadiusPx": self.head_radius_px,
            "calibrated": self.calibrated,
        }

    @staticmethod
    def from_dict(d: dict) -> "Calibration":
        return Calibration(
            scale_x=float(d.get("scaleX", 0)), scale_y=float(d.get("scaleY", 0)),
            offset_x=float(d.get("offsetX", 0)), offset_y=float(d.get("offsetY", 0)),
            roi=list(d.get("roi", [])), head_radius_px=float(d.get("headRadiusPx", 12)),
            calibrated=bool(d.get("calibrated", False)),
        )


class CVAnalyzer:
    """Per-printer stateful CV analyzer."""

    def __init__(self, calibration: Calibration | None = None) -> None:
        self.calibration = calibration or Calibration()
        self._background: np.ndarray | None = None
        self._baseline_acc: np.ndarray | None = None
        self._baseline_count = 0
        self._prev_gray: np.ndarray | None = None
        self._prev_fg_area: int = 0
        self._prev_fg_at: float = 0.0
        self._hash_history: deque[str] = deque(maxlen=8)
        self._identical_since: float | None = None
        self._brightness_history: deque[float] = deque(maxlen=10)
        self._fg_history: deque[tuple[float, int]] = deque(maxlen=30)
        self._last_assessment: CVAssessment | None = None

    # -- calibration -----------------------------------------------------------
    def set_calibration(self, cal: Calibration) -> None:
        self.calibration = cal

    def auto_detect_roi(self, frame_bgr: np.ndarray) -> list[list[float]]:
        """Heuristic build-plate ROI detection: largest stable bright region."""
        gray = _to_work_gray(frame_bgr)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        _, thresh = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        h, w = gray.shape
        best = None
        best_area = (h * w) * 0.08  # ignore tiny specks
        for c in contours:
            x, y, cw, ch = cv2.boundingRect(c)
            area = cw * ch
            if area > best_area and area < h * w * 0.95:
                best_area = area
                best = (x, y, cw, ch)
        if best is None:
            return []
        x, y, cw, ch = best
        return [[round(x / w, 4), round(y / h, 4), round(cw / w, 4), round(ch / h, 4)]]

    # -- baseline ----------------------------------------------------------------
    def reset_baseline(self) -> None:
        self._baseline_acc = None
        self._baseline_count = 0
        self._background = None

    def add_baseline_frame(self, frame_bgr: np.ndarray) -> bool:
        """Accumulate baseline frames; returns True once a background exists."""
        gray = _to_work_gray(frame_bgr).astype(np.float32)
        if self._baseline_acc is None:
            self._baseline_acc = gray
            self._baseline_count = 1
        else:
            self._baseline_acc = 0.8 * self._baseline_acc + 0.2 * gray
            self._baseline_count += 1
        if self._baseline_count >= 5:
            self._background = self._baseline_acc.astype(np.uint8)
        return self._background is not None

    @property
    def has_baseline(self) -> bool:
        return self._background is not None

    # -- main analysis ------------------------------------------------------------
    def analyze(
        self,
        frame_bgr: np.ndarray,
        state: PrinterState | None = None,
        expected_growth_per_s: float | None = None,
    ) -> CVAssessment:
        now = time.time()
        notes: list[str] = []
        signals: dict[str, float] = {}

        gray_work = _to_work_gray(frame_bgr)
        h, w = gray_work.shape

        # -- lighting normalization ------------------------------------------------
        brightness = float(gray_work.mean())
        self._brightness_history.append(brightness)
        baseline_brightness = float(self._baseline_acc.mean()) if self._baseline_acc is not None else brightness
        lighting_shift = False
        if len(self._brightness_history) >= 5 and baseline_brightness > 0:
            ratio = brightness / baseline_brightness
            lighting_shift = ratio > 1.25 or ratio < 0.8
            if lighting_shift:
                notes.append(f"lighting shift detected (brightness ratio {ratio:.2f})")
                signals["lighting_shift"] = min(1.0, abs(ratio - 1.0))
        # normalize current frame to baseline brightness for comparison
        norm = gray_work
        if self._background is not None and baseline_brightness > 1:
            scale = baseline_brightness / max(brightness, 1.0)
            norm = np.clip(gray_work.astype(np.float32) * scale, 0, 255).astype(np.uint8)

        # -- frozen / stale detection ------------------------------------------------
        import hashlib

        digest = hashlib.md5(frame_bgr.tobytes()).hexdigest()
        self._hash_history.append(digest)
        if len(self._hash_history) >= 3 and len(set(self._hash_history)) == 1:
            if self._identical_since is None:
                self._identical_since = now
            frozen_s = now - self._identical_since
            frozen = frozen_s >= 10.0
            signals["frozen"] = min(1.0, frozen_s / 30.0)
            if frozen:
                notes.append(f"webcam frozen for {frozen_s:.0f}s (identical frames)")
        else:
            self._identical_since = None
            frozen = False

        # -- ROI mask -----------------------------------------------------------------
        roi_mask = None
        if self.calibration.roi:
            roi_mask = np.zeros((h, w), np.uint8)
            for rect in self.calibration.roi:
                if len(rect) != 4:
                    continue
                x, y, rw, rh = rect
                cv2.rectangle(roi_mask, (int(x * w), int(y * h)),
                              (int((x + rw) * w), int((y + rh) * h)), 255, -1)
        else:
            notes.append("no camera calibration/ROI configured - using full frame")

        # -- foreground vs background ---------------------------------------------------
        fg_area = None
        fg_bbox = None
        growth_rate = None
        if self._background is not None:
            diff = cv2.absdiff(norm, self._background)
            _, fg = cv2.threshold(diff, 22, 255, cv2.THRESH_BINARY)
            fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
            fg = cv2.dilate(fg, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
            if roi_mask is not None:
                fg = cv2.bitwise_and(fg, roi_mask)
            # print-head masking via calibrated projection
            if (
                state is not None
                and state.position.x is not None
                and state.position.y is not None
                and self.calibration.calibrated
            ):
                px = self.calibration.project(state.position.x, state.position.y)
                if px is not None:
                    cv2.circle(fg, px, int(self.calibration.head_radius_px), 0, -1)
            elif state is not None and state.position.x is not None:
                notes.append("head masking unavailable (camera not calibrated)")

            fg_area = int(cv2.countNonZero(fg))
            coords = cv2.findNonZero(fg)
            if coords is not None:
                x, y, bw, bh = cv2.boundingRect(coords)
                fg_bbox = [x, y, bw, bh]

            # growth tracking
            if self._prev_fg_at:
                dt = now - self._prev_fg_at
                if dt > 0 and fg_area is not None:
                    observed = max(0, fg_area - self._prev_fg_area) / max(dt, 1e-6)
                    if expected_growth_per_s and expected_growth_per_s > 0:
                        growth_rate = observed / expected_growth_per_s
                        signals["no_growth"] = _severity_from_ratio(1.0 - growth_rate)
                    self._fg_history.append((now, fg_area))
            self._prev_fg_area = fg_area or 0
            self._prev_fg_at = now

            # spaghetti heuristic: very dispersed foreground with low fill
            if fg_bbox and fg_area:
                bx, by, bw, bh = fg_bbox
                fill = fg_area / max(1, bw * bh)
                span = (bw * bh) / max(1, w * h)
                if span > 0.5 and fill < 0.12:
                    signals["dispersed"] = min(1.0, (0.12 - fill) / 0.12)
                    notes.append("foreground dispersed across large area (possible spaghetti)")
        else:
            notes.append("no visual baseline yet")

        # -- motion (head movement) ------------------------------------------------------
        motion = None
        if self._prev_gray is not None and self._prev_gray.shape == norm.shape:
            frame_diff = cv2.absdiff(norm, self._prev_gray)
            motion = float(frame_diff.mean()) / 255.0
            signals["motion"] = min(1.0, motion * 8)
        self._prev_gray = norm

        # -- temperature-driven sanity (advisory only) ----------------------------------
        if state is not None:
            t = state.temps
            if t.nozzle_target and t.nozzle is not None:
                if t.nozzle < t.nozzle_target - 15 and state.print.state == PrintState.PRINTING:
                    signals["temperature"] = min(1.0, (t.nozzle_target - t.nozzle) / 40.0)
                    notes.append("nozzle well below target while printing")
            if t.bed_target and t.bed is not None:
                if t.bed < t.bed_target - 10 and state.print.state == PrintState.PRINTING:
                    signals.setdefault("temperature", 0.0)
                    signals["temperature"] = min(1.0, max(signals.get("temperature", 0),
                                                          (t.bed_target - t.bed) / 30.0))
                    notes.append("bed well below target while printing")

        assessment = CVAssessment(
            at=now,
            signals=signals,
            growth_rate=growth_rate,
            motion=motion,
            frozen=bool(frozen),
            lighting_shift=lighting_shift,
            fg_area=fg_area,
            fg_bbox=fg_bbox,
            notes=notes,
        )
        self._last_assessment = assessment
        return assessment

    def snapshot_debug_image(self, frame_bgr: np.ndarray) -> np.ndarray:
        """Annotated copy for evidence images (fg outline + head position)."""
        img = frame_bgr.copy()
        small = _to_work_gray(frame_bgr)
        if self._background is not None:
            diff = cv2.absdiff(small, self._background)
            _, fg = cv2.threshold(diff, 22, 255, cv2.THRESH_BINARY)
            contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            big = cv2.resize(img, (small.shape[1], small.shape[0]))
            cv2.drawContours(big, contours, -1, (0, 255, 0), 1)
            img = cv2.resize(big, (img.shape[1], img.shape[0]))
        return img


def _to_work_gray(frame_bgr: np.ndarray) -> np.ndarray:
    if frame_bgr.ndim == 3:
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    else:
        gray = frame_bgr
    h, w = gray.shape
    if w != WORK_WIDTH:
        scale = WORK_WIDTH / w
        gray = cv2.resize(gray, (WORK_WIDTH, max(1, int(h * scale))))
    return gray


def _severity_from_ratio(deficit: float) -> float:
    """Map growth deficit (0..1) to a severity signal, saturating at 1."""
    return float(min(1.0, max(0.0, deficit)))