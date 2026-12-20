"""Failure detection: fuses telemetry, CV signals and AI assessments into
scored failure candidates with hysteresis.

Key design rules from the V1 spec:
- Silent extrusion failure is the priority: mechanically active motion WITH
  expected extrusion but no observed deposit/growth is the canonical signal.
- No single signal is conclusive. Confidence accumulates over consistent
  observations and decays when the print recovers.
- Categories that cannot be observed from the available data are explicitly
  marked unobservable rather than silently "passing".
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..printers.base import PrinterState, PrintState, MachineState
from .cv import CVAssessment

# Weight of each reinforcing signal per observation, per category.
_WEIGHTS: dict[str, dict[str, float]] = {
    "extrusion_failure": {"no_growth": 0.45, "motion": 0.15, "telemetry_active": 0.25},
    "partial_extrusion": {"partial_growth": 0.5, "motion": 0.1, "telemetry_active": 0.2},
    "clog": {"partial_growth": 0.4, "telemetry_active": 0.2, "temp_ok": 0.15},
    "midair_printing": {"no_growth_extrusion_expected": 0.5, "telemetry_active": 0.2},
    "spaghetti": {"dispersed": 0.6, "motion": 0.1, "telemetry_active": 0.15},
    "detachment": {"fg_collapse": 0.5, "motion": 0.1, "telemetry_active": 0.2},
    "warping": {"fg_shrink_bottom": 0.4, "telemetry_active": 0.2},
    "layer_shift": {},  # requires geometry comparison; unobservable in V1
    "first_layer": {"no_growth": 0.35, "telemetry_active": 0.2, "early_job": 0.2},
    "no_progress": {"no_layer_progress": 0.6, "motion": 0.1},
    "temperature": {"temperature": 0.6},
    "camera_frozen": {"frozen": 0.8},
    "camera_unavailable": {"camera_down": 0.8},
    "connectivity": {"disconnected": 0.7},
    "unknown": {},
}

UNOBSERVABLE = {"layer_shift", "warping"}  # documented limitations for V1

# Signals that describe *conditions* rather than anomalies (the machine is
# printing / heated / moving, or the job is young).  They may amplify real
# evidence, but on their own must never build a case: otherwise every
# category carrying a context weight would accumulate without bound during
# any healthy print and scores could never decay back down (the module
# contract is "decays when the print recovers").
_CONTEXT_SIGNALS = frozenset({"telemetry_active", "temp_ok", "early_job", "motion"})

OBSERVATION_INTERVAL_S = 5.0


@dataclass
class FailureCandidate:
    category: str
    confidence: float
    observations: int
    first_seen: float
    last_seen: float
    explanation: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    job_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "category": self.category,
            "confidence": round(self.confidence, 3),
            "observations": self.observations,
            "firstSeen": self.first_seen,
            "lastSeen": self.last_seen,
            "explanation": self.explanation,
            "evidence": self.evidence,
            "jobId": self.job_id,
        }


@dataclass
class _Tracker:
    category: str
    score: float = 0.0
    observations: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)
    job_id: str | None = None


class FailureTracker:
    """Per-printer stateful detection. Call :meth:`update` once per cycle."""

    def __init__(self) -> None:
        self._trackers: dict[str, _Tracker] = {}
        self._last_layer: int | None = None
        self._last_layer_at: float = 0.0
        self._fg_area_history: list[tuple[float, int]] = []
        self._ai_verdict: dict[str, Any] | None = None

    # ------------------------------------------------------------------ update
    def update(
        self,
        state: PrinterState | None,
        cv: CVAssessment | None,
        ai: dict | None = None,
        camera_ok: bool = True,
        camera_configured: bool = True,
        early_job: bool = False,
        expected_extruding: bool | None = None,
        job_id: str | None = None,
        gcode_available: bool = False,
        now: float | None = None,
    ) -> list[FailureCandidate]:
        now = now or time.time()
        printing = bool(
            state
            and state.print.state in (PrintState.PRINTING,)
            and state.machine_state != MachineState.OFFLINE
        )
        signals = dict(cv.signals) if cv else {}

        # -- telemetry-driven signals ------------------------------------------
        if state is not None:
            if printing:
                signals["telemetry_active"] = 1.0
            if state.print.state == PrintState.PRINTING:
                layer = state.print.current_layer
                if layer is not None:
                    if self._last_layer is not None and layer > self._last_layer:
                        self._last_layer_at = now
                    self._last_layer = layer
                stalled = now - self._last_layer_at if self._last_layer_at else 0.0
                if self._last_layer and self._last_layer_at and stalled > 240:
                    signals["no_layer_progress"] = min(1.0, stalled / 600.0)
            if state.temps.nozzle_target:
                t = state.temps
                if t.nozzle is not None and t.nozzle >= t.nozzle_target - 8:
                    signals["temp_ok"] = 1.0

        if cv is not None:
            if cv.fg_area is not None:
                self._fg_area_history.append((now, cv.fg_area))
                self._fg_area_history = [h for h in self._fg_area_history if now - h[0] < 600]
                if len(self._fg_area_history) >= 4:
                    old = self._fg_area_history[0][1]
                    new = self._fg_area_history[-1][1]
                    if old > 200 and new < old * 0.5:
                        signals["fg_collapse"] = min(1.0, (old - new) / old * 2)
            # partial growth: ratio in the "sluggish but not zero" band
            if cv.growth_rate is not None and 0.15 < cv.growth_rate < 0.65 and printing:
                signals["partial_growth"] = min(1.0, (0.65 - cv.growth_rate) / 0.5)

        if early_job:
            signals["early_job"] = 1.0
        if camera_configured and not camera_ok:
            signals["camera_down"] = 1.0
        if state is None:
            signals["disconnected"] = 1.0
        # mid-air printing: gcode expects extrusion but no deposit is growing
        if signals.get("no_growth") and expected_extruding is True and printing:
            signals["no_growth_extrusion_expected"] = signals["no_growth"]

        if ai:
            self._ai_verdict = ai

        # -- score every category ------------------------------------------------
        candidates: list[FailureCandidate] = []
        for category, weights in _WEIGHTS.items():
            if not weights:
                continue
            tracker = self._trackers.setdefault(category, _Tracker(category=category))
            reinforce = 0.0
            detail: dict[str, float] = {}
            has_anomaly = False
            for sig, w in weights.items():
                v = signals.get(sig)
                if v:
                    reinforce += w * float(v)
                    detail[sig] = round(float(v), 3)
                    if sig not in _CONTEXT_SIGNALS:
                        has_anomaly = True
            if not has_anomaly:
                # context-only observation (printing/heated/moving/young job):
                # no case built -> falls through to the decay branch
                reinforce = 0.0

            # category-specific gates
            if category in ("extrusion_failure", "partial_extrusion", "first_layer",
                            "midair_printing", "clog") and not printing:
                reinforce = 0.0
            if category == "extrusion_failure" and expected_extruding is False:
                reinforce = 0.0  # gcode says this segment is travel-heavy
            if category == "camera_frozen" and not printing:
                # a frozen camera matters mainly while printing
                reinforce *= 0.5
            if category == "connectivity" and not printing:
                reinforce *= 0.5

            # AI corroboration
            ai_boost = 0.0
            if ai and self._ai_verdict_matches(ai, category):
                ai_boost = 0.2 * float(ai.get("confidence") or 0.5)
            if reinforce > 0 or ai_boost > 0:
                tracker.score = min(1.0, tracker.score + 0.35 * (reinforce + ai_boost))
                tracker.observations += 1
                tracker.first_seen = tracker.first_seen or now
                tracker.last_seen = now
                tracker.job_id = job_id
                tracker.evidence = {
                    "signals": detail,
                    "cv": cv.to_dict() if cv else None,
                    "ai": ai if ai else None,
                    "telemetry": _telemetry_excerpt(state),
                }
            else:
                tracker.score *= 0.7  # decay on non-supporting observation
                if tracker.score < 0.05:
                    tracker.score = 0.0
                    tracker.observations = 0
                    tracker.first_seen = 0.0

        for tracker in self._trackers.values():
            if tracker.score >= 0.25:
                candidates.append(FailureCandidate(
                    category=tracker.category,
                    confidence=min(1.0, tracker.score),
                    observations=tracker.observations,
                    first_seen=tracker.first_seen,
                    last_seen=tracker.last_seen,
                    explanation=_explain(tracker.category, tracker.evidence, self._ai_verdict),
                    evidence=tracker.evidence,
                    job_id=tracker.job_id,
                ))
        candidates.sort(key=lambda c: -c.confidence)
        return candidates

    @staticmethod
    def _ai_verdict_matches(ai: dict, category: str) -> bool:
        cat = ai.get("category")
        verdict = ai.get("verdict")
        if verdict not in ("suspected_failure", "confirmed_failure"):
            return False
        return cat == category or category == "unknown"

    def inject(self, category: str, confidence: float, explanation: str,
               now: float | None = None) -> FailureCandidate:
        """Force a score for a telemetry-driven category (bypasses signal fusion).

        Used for categories like ``connectivity`` whose evidence comes from the
        adapter lifecycle rather than from the per-cycle signal pipeline.
        """
        now = now or time.time()
        tracker = self._trackers.setdefault(category, _Tracker(category=category))
        tracker.score = min(1.0, max(tracker.score, confidence))
        tracker.observations += 1
        tracker.first_seen = tracker.first_seen or now
        tracker.last_seen = now
        tracker.evidence = dict(tracker.evidence)
        tracker.evidence["injected"] = round(confidence, 3)
        return FailureCandidate(
            category=category, confidence=tracker.score, observations=tracker.observations,
            first_seen=tracker.first_seen, last_seen=now,
            explanation=explanation, evidence=tracker.evidence, job_id=tracker.job_id,
        )

    def score(self, category: str) -> float:
        """Raw current score for a category (0.0 when never tracked).

        Used by the engine to resolve failures: candidate lists only carry
        scores >= 0.25, but resolution needs the decayed value too.
        """
        t = self._trackers.get(category)
        return t.score if t is not None else 0.0

    def reset(self) -> None:
        self._trackers.clear()
        self._last_layer = None
        self._last_layer_at = 0.0
        self._fg_area_history.clear()
        self._ai_verdict = None

    def active(self, min_confidence: float = 0.25) -> list[FailureCandidate]:
        return [
            FailureCandidate(
                category=t.category, confidence=min(1.0, t.score), observations=t.observations,
                first_seen=t.first_seen, last_seen=t.last_seen,
                explanation=_explain(t.category, t.evidence, self._ai_verdict),
                evidence=t.evidence, job_id=t.job_id,
            )
            for t in self._trackers.values() if t.score >= min_confidence
        ]


def _telemetry_excerpt(state: PrinterState | None) -> dict | None:
    if state is None:
        return None
    return {
        "machineState": state.machine_state,
        "printState": state.print.state,
        "layer": state.print.current_layer,
        "totalLayers": state.print.total_layers,
        "progressPct": state.print.progress_pct,
        "nozzle": state.temps.nozzle,
        "bed": state.temps.bed,
        "position": [state.position.x, state.position.y, state.position.z],
        "receivedAt": state.received_at,
    }


def _explain(category: str, evidence: dict, ai: dict | None) -> str:
    parts = []
    sigs = evidence.get("signals", {})
    if sigs:
        parts.append("signals: " + ", ".join(f"{k}={v}" for k, v in sigs.items()))
    if ai and ai.get("explanation"):
        parts.append(f"AI: {ai['explanation']}")
    if category in UNOBSERVABLE:
        parts.append("note: limited observability from current camera/telemetry")
    return "; ".join(parts) or category