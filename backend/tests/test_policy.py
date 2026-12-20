"""Area 1: deterministic automated-pause policy engine.

Pure-function tests for evaluate(), effective_mode(), effective_sensitivity()
and effective_pause_policy() — exhaustive, including every negative gate.
"""
import time

import pytest

from app.monitoring.policy import (
    PauseContext,
    PolicyDecision,
    effective_mode,
    effective_pause_policy,
    effective_sensitivity,
    evaluate,
)


def make_ctx(**overrides) -> PauseContext:
    base = dict(
        category="extrusion_failure",
        mode="auto_pause",
        printing=True,
        print_state="printing",
        evidence_age_s=1.0,
        observations=5,
        confidence=0.9,
        last_auto_pause_at=None,
        job_id_at_detection="job1",
        current_job_id="job1",
        pending_action=False,
        min_confidence=0.75,
        confirm_observations=3,
        cooldown_s=180.0,
        now=1000.0,
    )
    base.update(overrides)
    return PauseContext(**base)


class TestEvaluateHappyPath:
    def test_all_gates_pass(self):
        decision = evaluate(make_ctx())
        assert decision.allow is True
        assert decision.reasons == []

    def test_boundary_values_pass(self):
        # confidence exactly at threshold, observations exactly at minimum,
        # evidence exactly at max age
        ctx = make_ctx(confidence=0.75, observations=3, evidence_age_s=60.0)
        assert evaluate(ctx).allow is True

    def test_zero_confidence_threshold(self):
        ctx = make_ctx(confidence=0.0, min_confidence=0.0)
        assert evaluate(ctx).allow is True


class TestEvaluateNegativeGates:
    def test_mode_disabled_blocks(self):
        d = evaluate(make_ctx(mode="disabled"))
        assert d.allow is False
        assert any("disabled" in r for r in d.reasons)

    def test_mode_monitor_blocks(self):
        d = evaluate(make_ctx(mode="monitor"))
        assert d.allow is False
        assert "monitor" in d.reasons[0]

    def test_mode_short_circuits_other_gates(self):
        # even with every other gate failing, only the mode reason is reported
        d = evaluate(make_ctx(mode="monitor", printing=False, observations=0,
                              confidence=0.0, pending_action=True))
        assert d.allow is False
        assert len(d.reasons) == 1

    def test_not_printing_blocks(self):
        d = evaluate(make_ctx(printing=False, print_state="idle"))
        assert d.allow is False
        assert any("not actively printing" in r for r in d.reasons)

    def test_stale_evidence_blocks(self):
        d = evaluate(make_ctx(evidence_age_s=61.0, max_evidence_age_s=60.0))
        assert d.allow is False
        assert any("stale" in r for r in d.reasons)

    def test_few_observations_block(self):
        d = evaluate(make_ctx(observations=2, confirm_observations=3))
        assert d.allow is False
        assert any("observations" in r for r in d.reasons)

    def test_low_confidence_blocks(self):
        d = evaluate(make_ctx(confidence=0.74, min_confidence=0.75))
        assert d.allow is False
        assert any("confidence" in r for r in d.reasons)

    def test_cooldown_blocks(self):
        ctx = make_ctx(last_auto_pause_at=1000.0 - 100.0, cooldown_s=180.0, now=1000.0)
        d = evaluate(ctx)
        assert d.allow is False
        assert any("cooldown" in r for r in d.reasons)

    def test_cooldown_expired_allows(self):
        ctx = make_ctx(last_auto_pause_at=1000.0 - 181.0, cooldown_s=180.0, now=1000.0)
        assert evaluate(ctx).allow is True

    def test_job_change_blocks(self):
        d = evaluate(make_ctx(job_id_at_detection="job1", current_job_id="job2"))
        assert d.allow is False
        assert any("job changed" in r for r in d.reasons)

    def test_job_cleared_blocks(self):
        # detection started on a job that has since ended (current is None)
        d = evaluate(make_ctx(job_id_at_detection="job1", current_job_id=None))
        assert d.allow is False

    def test_no_detection_job_allows(self):
        # job_id_at_detection None -> job-change gate is skipped
        d = evaluate(make_ctx(job_id_at_detection=None, current_job_id=None))
        assert d.allow is True

    def test_pending_action_blocks(self):
        d = evaluate(make_ctx(pending_action=True))
        assert d.allow is False
        assert any("pending" in r for r in d.reasons)

    def test_multiple_reasons_accumulate(self):
        d = evaluate(make_ctx(printing=False, observations=0, confidence=0.1,
                              pending_action=True))
        assert d.allow is False
        assert len(d.reasons) == 4

    def test_decision_is_dataclass(self):
        d = evaluate(make_ctx())
        assert isinstance(d, PolicyDecision)


class TestEffectiveMode:
    def test_printer_category_mode_wins(self):
        ps = {"categoryModes": {"spaghetti": "auto_pause"}, "controlMode": "disabled"}
        gs = {"categoryModes": {"spaghetti": "monitor"}, "controlMode": "auto_pause"}
        assert effective_mode("spaghetti", ps, gs) == "auto_pause"

    def test_printer_control_mode_beats_global_category(self):
        ps = {"controlMode": "auto_pause"}
        gs = {"categoryModes": {"spaghetti": "monitor"}, "controlMode": "monitor"}
        assert effective_mode("spaghetti", ps, gs) == "auto_pause"

    def test_global_category_mode_beats_global_control(self):
        ps = {}
        gs = {"categoryModes": {"clog": "disabled"}, "controlMode": "auto_pause"}
        assert effective_mode("clog", ps, gs) == "disabled"

    def test_global_control_mode_fallback(self):
        ps = {}
        gs = {"controlMode": "auto_pause"}
        assert effective_mode("warping", ps, gs) == "auto_pause"

    def test_empty_everything_defaults_to_monitor(self):
        assert effective_mode("spaghetti", {}, {}) == "monitor"

    def test_missing_category_in_printer_map_falls_through(self):
        ps = {"categoryModes": {"other": "auto_pause"}}
        gs = {"categoryModes": {"spaghetti": "disabled"}, "controlMode": "monitor"}
        assert effective_mode("spaghetti", ps, gs) == "disabled"

    def test_none_category_modes_dict_is_tolerated(self):
        ps = {"categoryModes": None, "controlMode": None}
        gs = {"controlMode": "auto_pause"}
        assert effective_mode("spaghetti", ps, gs) == "auto_pause"


class TestEffectiveSensitivity:
    def test_printer_override_wins(self):
        ps = {"categorySensitivity": {"spaghetti": 0.9}}
        gs = {"categorySensitivity": {"spaghetti": 0.1}}
        assert effective_sensitivity("spaghetti", ps, gs) == 0.9

    def test_global_override(self):
        ps = {}
        gs = {"categorySensitivity": {"clog": 0.3}}
        assert effective_sensitivity("clog", ps, gs) == 0.3

    def test_default_is_half(self):
        assert effective_sensitivity("unknown-cat", {}, {}) == 0.5

    def test_string_value_coerced(self):
        gs = {"categorySensitivity": {"temperature": "0.8"}}
        assert effective_sensitivity("temperature", {}, gs) == 0.8


class TestEffectivePausePolicy:
    def test_printer_pause_overrides_global(self):
        ps = {"pause": {"minConfidence": 0.5}}
        gs = {"pause": {"minConfidence": 0.75, "cooldownS": 180.0}}
        merged = effective_pause_policy(ps, gs)
        assert merged["minConfidence"] == 0.5
        assert merged["cooldownS"] == 180.0  # untouched keys survive

    def test_no_printer_pause_returns_global(self):
        gs = {"pause": {"minConfidence": 0.6}}
        assert effective_pause_policy({}, gs) == {"minConfidence": 0.6}

    def test_nothing_configured_returns_empty(self):
        assert effective_pause_policy({}, {}) == {}


class TestPauseContextDefaults:
    def test_now_defaults_to_wall_clock(self):
        before = time.time()
        ctx = PauseContext(category="x", mode="monitor", printing=False,
                           print_state="idle", evidence_age_s=0.0, observations=0,
                           confidence=0.0, last_auto_pause_at=None,
                           job_id_at_detection=None, current_job_id=None,
                           pending_action=False, min_confidence=0.75,
                           confirm_observations=3, cooldown_s=180.0)
        assert ctx.now >= before
        assert ctx.max_evidence_age_s == 60.0