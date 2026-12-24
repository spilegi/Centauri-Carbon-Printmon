"""G-code parsing for G-code-aware monitoring.

Handles the constructs that matter for extrusion expectation:
- G0/G1 moves; travel vs extrusion distinction (E delta)
- G92 (coordinate/extruder reset) and absolute/relative extrusion (M82/M83)
- G92 E0 resets mid-file (common with multi-extruder / AFC systems)
- Retractions (E-only moves, both absolute and relative)
- Layer boundaries from ``;LAYER:n`` comments and Z-height changes
- Per-layer extrusion accumulation and expected-geometry estimates

The parser is streaming and tolerant: comments, unknown codes and malformed
lines are skipped. External data is untrusted — nothing here executes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

LAYER_RE = re.compile(r";\s*LAYER:\s*([0-9]+)", re.IGNORECASE)
# Note: "; Z CHANGE" slicer comments (PrusaSlicer) are intentionally not
# parsed — layer boundaries come from ;LAYER:n comments and Z changes on
# move lines (feed_line), which is what actually matters for expectations.


@dataclass
class LayerSummary:
    index: int
    extrusion_mm: float = 0.0
    travel_mm: float = 0.0
    retract_count: int = 0
    z: float | None = None
    line_start: int = 0
    line_end: int = 0


@dataclass
class GcodeSummary:
    total_layers: int = 0
    layers: list[LayerSummary] = field(default_factory=list)
    total_extrusion_mm: float = 0.0
    total_travel_mm: float = 0.0
    total_retracts: int = 0
    filament_diameter_mm: float = 1.75
    absolute_extrusion: bool = True
    has_errors: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def filament_volume_mm3(self) -> float:
        r = self.filament_diameter_mm / 2.0
        return 3.141592653589793 * r * r * self.total_extrusion_mm

    @property
    def filament_length_m(self) -> float:
        # extrusion length along the filament path equals path length for a
        # constant-diameter filament: volume / cross-section = length.
        return self.total_extrusion_mm / 1000.0

    def layer_at_progress(self, pct: float) -> int | None:
        """Map a print-percentage to a layer using extrusion-weighted position."""
        if not self.layers or self.total_extrusion_mm <= 0:
            return None
        target = self.total_extrusion_mm * max(0.0, min(1.0, pct / 100.0))
        acc = 0.0
        for layer in self.layers:
            acc += layer.extrusion_mm
            if acc >= target:
                return layer.index
        return self.layers[-1].index

    def expected_extrusion_fraction(self, layer: int) -> float | None:
        """Fraction of total extrusion expected to be done by end of `layer`."""
        if not self.layers or self.total_extrusion_mm <= 0:
            return None
        acc = 0.0
        for l in self.layers:
            acc += l.extrusion_mm
            if l.index == layer:
                return acc / self.total_extrusion_mm
        return None


class GcodeStreamParser:
    """Incremental parser for streaming use (e.g. partial downloads)."""

    def __init__(self, filament_diameter: float = 1.75) -> None:
        self.absolute = True
        self.x = 0.0
        self.y = 0.0
        self.z = 0.0
        self.e = 0.0
        self.feedrate = 60.0  # mm/min default-ish
        self.current_layer = 0
        self._layer_summaries: dict[int, LayerSummary] = {}
        self._last_z: float | None = None
        self.total_extrusion = 0.0
        self.total_travel = 0.0
        self.total_retracts = 0
        self.line_no = 0
        self.filament_diameter = filament_diameter

    def _layer_summary(self, index: int) -> LayerSummary:
        if index not in self._layer_summaries:
            self._layer_summaries[index] = LayerSummary(index=index, line_start=self.line_no, z=self.z)
        return self._layer_summaries[index]

    def feed_line(self, line: str) -> None:
        self.line_no += 1
        stripped = line.strip()
        if not stripped:
            return
        # comments carry layer metadata
        if stripped.startswith(";"):
            m = LAYER_RE.match(stripped)
            if m:
                self.current_layer = int(m.group(1))
            return
        # strip inline comments
        if ";" in stripped:
            stripped = stripped.split(";", 1)[0].strip()
        if not stripped:
            return
        code, _, args = stripped.partition(" ")
        code = code.upper()
        params = _parse_params(args)

        if code == "G92":
            if "E" in params:
                self.e = params["E"]
            if "X" in params:
                self.x = params["X"]
            if "Y" in params:
                self.y = params["Y"]
            if "Z" in params:
                self.z = params["Z"]
            return
        if code == "M82":
            self.absolute = True
            return
        if code == "M83":
            self.absolute = False
            return
        if code in ("G0", "G1"):
            nx = params.get("X", self.x)
            ny = params.get("Y", self.y)
            nz = params.get("Z", self.z)
            dist = ((nx - self.x) ** 2 + (ny - self.y) ** 2) ** 0.5
            e_val = params.get("E")
            e_delta = 0.0
            if e_val is not None:
                e_delta = e_val - self.e if self.absolute else e_val
            if "F" in params:
                self.feedrate = params["F"]
            self.x, self.y, self.z = nx, ny, nz
            if e_val is not None:
                self.e = e_val if self.absolute else self.e + e_delta

            layer_idx = self.current_layer
            if nz != self._last_z and self._last_z is not None and abs(nz - self._last_z) > 1e-6:
                # Z changed without a layer comment: treat as new layer
                self.current_layer += 1
                layer_idx = self.current_layer
            self._last_z = nz

            summary = self._layer_summary(layer_idx)
            summary.line_end = self.line_no
            summary.z = nz

            if abs(e_delta) > 1e-9 and dist > 1e-9:
                self.total_extrusion += dist
                summary.extrusion_mm += dist
            elif abs(e_delta) > 1e-9 and dist <= 1e-9:
                # pure retraction / extrusion in place
                if e_delta < 0:
                    self.total_retracts += 1
                    summary.retract_count += 1
                else:
                    summary.extrusion_mm += dist  # ~0 anyway
            elif dist > 1e-9:
                self.total_travel += dist
                summary.travel_mm += dist
            return
        if code == "G90":
            return
        if code == "G91":
            return
        return

    def feed(self, text: str) -> None:
        for line in text.splitlines():
            self.feed_line(line)

    def summary(self) -> GcodeSummary:
        layers = sorted(self._layer_summaries.values(), key=lambda s: s.index)
        # normalize layer indices to 1..N if parser saw none
        s = GcodeSummary(
            total_layers=len(layers),
            layers=layers,
            total_extrusion_mm=self.total_extrusion,
            total_travel_mm=self.total_travel,
            total_retracts=self.total_retracts,
            filament_diameter_mm=self.filament_diameter,
            absolute_extrusion=self.absolute,
        )
        return s


def _parse_params(args: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for token in args.split():
        if len(token) < 2:
            continue
        key = token[0].upper()
        try:
            out[key] = float(token[1:])
        except ValueError:
            continue
    return out


def parse_gcode_file(path: Path, chunk_size: int = 1 << 20) -> GcodeSummary:
    """Parse a G-code file from disk with a streaming parser."""
    parser = GcodeStreamParser()
    carry = ""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            data = carry + chunk
            newline = data.rfind("\n")
            if newline == -1:
                carry = data
                continue
            parser.feed(data[: newline + 1])
            carry = data[newline + 1:]
    if carry.strip():
        parser.feed_line(carry)
    return parser.summary()