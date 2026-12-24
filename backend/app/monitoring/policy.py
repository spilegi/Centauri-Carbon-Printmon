"""Deterministic automated-pause policy engine.

Pure functions only — no I/O — so the exact authorization logic is unit
testable. The engine NEVER resumes or cancels prints; it only authorizes
pause commands, and only when every gate passes:

1. Operating mode for the category (and printer) is ``auto_pause``.
2. Printer is actively printing (confirmed via telemetry).
3. Evidence is current (younger than max_evidence_age_s).
4. Enough consistent observations (>= confirm_observations).
5. Confidence >= min_confidence.
6. Cooldown since the last automated pause has elapsed.
7. The active job has not changed since detection started.
8. No conflicting control action is pending.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class PauseContext:
    category: str
    mode: str                      # disabled | monitor | auto_pause
    printing: bool                 # telemetry confirms active print
    print_state: str
    evidence_age_s: float          # age of the strongest evidence
    observations: int              # consecutive consistent observations
    confidence: float              # 0..1
    last_auto_pause_at: float | None
    job_id_at_detection: str | None
    current_job_id: str | None
    pending_action: bool
    min_confidence: float
    confirm_observations: int
    cooldown_s: float
    max_evidence_age_s: float = 60.0
    now: float = field(default_factory=time.time)


@dataclass
class PolicyDecision:
    allow: bool
    reasons: list[str] = field(default_factory=list)


def evaluate(ctx: PauseContext) -> PolicyDecision:
    reasons: list[str] = []

    if ctx.mode != "auto_pause":
        return PolicyDecision(False, [f"mode is '{ctx.mode}', not 'auto_pause'"])

    if not ctx.printing:
        reasons.append(f"printer not actively printing (state={ctx.print_state})")

    if ctx.evidence_age_s > ctx.max_evidence_age_s:
        reasons.append(f"evidence stale ({ctx.evidence_age_s:.0f}s > {ctx.max_evidence_age_s:.0f}s)")

    if ctx.observations < ctx.confirm_observations:
        reasons.append(
            f"only {ctx.observations}/{ctx.confirm_observations} consistent observations"
        )

    if ctx.confidence < ctx.min_confidence:
        reasons.append(f"confidence {ctx.confidence:.2f} < threshold {ctx.min_confidence:.2f}")

    if ctx.last_auto_pause_at is not None:
        elapsed = ctx.now - ctx.last_auto_pause_at
        if elapsed < ctx.cooldown_s:
            reasons.append(
                f"cooldown active ({elapsed:.0f}s < {ctx.cooldown_s:.0f}s since last auto-pause)"
            )

    if ctx.job_id_at_detection is not None and ctx.current_job_id != ctx.job_id_at_detection:
        reasons.append("active print job changed since detection")

    if ctx.pending_action:
        reasons.append("another control action is pending")

    return PolicyDecision(allow=not reasons, reasons=reasons)


def effective_mode(
    category: str,
    printer_settings: dict,
    global_settings: dict,
) -> str:
    """Resolve the operating mode for a category with printer override precedence.

    Precedence: printer categoryModes -> printer controlMode -> global
    categoryModes -> global controlMode.
    """
    cat_modes = (printer_settings.get("categoryModes") or {})
    if category in cat_modes:
        return cat_modes[category]
    pc = printer_settings.get("controlMode")
    if pc:
        return pc
    g_cat = (global_settings.get("categoryModes") or {})
    if category in g_cat:
        return g_cat[category]
    return global_settings.get("controlMode", "monitor")


def effective_sensitivity(category: str, printer_settings: dict, global_settings: dict) -> float:
    ps = (printer_settings.get("categorySensitivity") or {})
    if category in ps:
        return float(ps[category])
    gs = (global_settings.get("categorySensitivity") or {})
    return float(gs.get(category, 0.5))


def effective_pause_policy(printer_settings: dict, global_settings: dict) -> dict:
    merged = dict(global_settings.get("pause", {}))
    merged.update(printer_settings.get("pause", {}) or {})
    return merged