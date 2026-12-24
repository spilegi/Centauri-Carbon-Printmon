"""Area 3: FailureTracker — score accumulation, decay, hysteresis constants,
inject(), AI corroboration boost, category gates.

Time is controlled via the explicit ``now=`` parameter (no sleeping).
"""
import pytest

from app.monitoring import engine
from app.monitoring.cv import CVAssessment
from app.monitoring.detection import (
    UNOBSERVABLE,
    FailureTracker,
)
from app.printers.base import (
    MachineState,
    PrintInfo,
    PrintState,
    PrinterState,
    Temps,
)

from conftest import printing_state

T0 = 1_000_000.0


def mk_state(layer=5, print_state=PrintState.PRINTING,
             machine_state=MachineState.PRINTING) -> PrinterState:
    st = printing_state(layer=layer)
    st.print.state = print_state
    st.machine_state = machine_state
    return st


def cv_assessment(now, **kw) -> CVAssessment:
    base = dict(at=now, signals={}, growth_rate=None, motion=None,
                frozen=False, lighting_shift=False, fg_area=None,
                fg_bbox=None, notes=[])
    base.update(kw)
    return CVAssessment(**base)


def cat(candidates, name):
    for c in candidates:
        if c.category == name:
            return c
    return None


class TestHysteresisConstants:
    def test_thresholds(self):
        assert engine.RECORD_THRESHOLD == 0.45
        assert engine.RESOLVE_THRESHOLD == 0.12
        assert engine.AI_TRIGGER_CONFIDENCE == 0.35

    def test_candidate_cut_is_below_record_threshold(self):
        # candidates are emitted at >= 0.25 so the engine can apply its own
        # record/resolve hysteresis on top
        t = FailureTracker()
        out = t.update(mk_state(), cv_assessment(T0, signals={"no_growth": 1.0,
                                                               "motion": 1.0}),
                       now=T0)
        ef = cat(out, "extrusion_failure")
        assert ef is not None  # 0.35 * 0.85 = 0.2975 >= 0.25
        assert ef.confidence == pytest.approx(0.2975)
        assert ef.confidence < engine.RECORD_THRESHOLD  # not recordable yet


class TestScoreAccumulation:
    def test_repeated_observations_accumulate(self):
        t = FailureTracker()
        confs = []
        for i in range(4):
            out = t.update(mk_state(),
                           cv_assessment(T0 + i, signals={"no_growth": 1.0,
                                                          "motion": 1.0}),
                           now=T0 + i)
            ef = cat(out, "extrusion_failure")
            assert ef is not None
            confs.append(ef.confidence)
        assert confs == sorted(confs)  # monotonically increasing
        assert confs[-1] == pytest.approx(min(1.0, 0.35 * 0.85 * 4))

    def test_score_capped_at_one(self):
        t = FailureTracker()
        for i in range(20):
            t.update(mk_state(),
                     cv_assessment(T0 + i, signals={"no_growth": 1.0,
                                                     "motion": 1.0}),
                     now=T0 + i)
        ef = cat(t.active(), "extrusion_failure")
        assert ef.confidence == pytest.approx(1.0)

    def test_observations_and_timestamps_tracked(self):
        t = FailureTracker()
        out = t.update(mk_state(), cv_assessment(T0, signals={"no_growth": 1.0}),
                       job_id="job-7", now=T0)
        out = t.update(mk_state(), cv_assessment(T0 + 10, signals={"no_growth": 1.0}),
                       job_id="job-7", now=T0 + 10)
        ef = cat(out, "extrusion_failure")
        assert ef.observations == 2
        assert ef.first_seen == T0
        assert ef.last_seen == T0 + 10
        assert ef.job_id == "job-7"

    def test_evidence_contains_signals_cv_telemetry(self):
        t = FailureTracker()
        out = t.update(mk_state(),
                       cv_assessment(T0, signals={"no_growth": 1.0,
                                                  "motion": 1.0}),
                       now=T0)
        ef = cat(out, "extrusion_failure")
        assert ef is not None
        ev = ef.evidence
        assert ev["signals"]["no_growth"] == 1.0
        assert ev["cv"] is not None and ev["cv"]["signals"]["no_growth"] == 1.0
        assert ev["telemetry"]["printState"] == PrintState.PRINTING


class TestDecay:
    def test_non_supporting_observations_decay_score(self):
        t = FailureTracker()
        # build up extrusion_failure
        for i in range(3):
            t.update(mk_state(), cv_assessment(T0 + i, signals={"no_growth": 1.0,
                                                                "motion": 1.0}),
                     now=T0 + i)
        before = cat(t.active(), "extrusion_failure").confidence
        # now everything recovers: no signals, idle printer
        idle = mk_state(print_state=PrintState.IDLE, machine_state=MachineState.IDLE)
        for i in range(3, 6):
            t.update(idle, cv_assessment(T0 + i * 10, signals={}), now=T0 + i * 10)
        after = cat(t.active(), "extrusion_failure")
        assert after is None or after.confidence < before

    def test_score_reset_below_005(self):
        t = FailureTracker()
        t.update(mk_state(), cv_assessment(T0, signals={"no_growth": 1.0}), now=T0)
        # 0.35*0.45 = 0.1575 after one obs; decay 0.1575*0.7^k
        idle = mk_state(print_state=PrintState.IDLE, machine_state=MachineState.IDLE)
        for i in range(1, 40):
            t.update(idle, None, now=T0 + i * 10)
        # 0.1575 * 0.7^k < 0.05 for k >= 4
        ef = cat(t.active(), "extrusion_failure")
        assert ef is None  # wiped: score 0, observations 0
        assert t._trackers["extrusion_failure"].observations == 0

    def test_decay_does_not_apply_to_supporting_categories(self):
        t = FailureTracker()
        for i in range(3):
            t.update(mk_state(),
                     cv_assessment(T0 + i, signals={"no_growth": 1.0,
                                                     "motion": 1.0}),
                     now=T0 + i)
        # spaghetti keeps reinforcing from the same CV frame
        out = t.update(mk_state(),
                       cv_assessment(T0 + 9, signals={"dispersed": 1.0}),
                       now=T0 + 9)
        sp = cat(out, "spaghetti")
        assert sp is not None  # 0.35*(0.6+0.15) = 0.2625 >= 0.25


class TestInject:
    def test_inject_sets_score_and_evidence(self):
        t = FailureTracker()
        cand = t.inject("connectivity", 0.9, "adapter disconnected", now=T0)
        assert cand.category == "connectivity"
        assert cand.confidence == pytest.approx(0.9)
        assert cand.observations == 1
        assert cand.evidence["injected"] == 0.9
        assert cat(t.active(), "connectivity") is not None

    def test_inject_never_lowers_score(self):
        t = FailureTracker()
        t.inject("connectivity", 0.8, "first", now=T0)
        cand = t.inject("connectivity", 0.3, "second", now=T0 + 1)
        assert cand.confidence == pytest.approx(0.8)  # max semantics

    def test_inject_cap_at_one(self):
        t = FailureTracker()
        cand = t.inject("x", 5.0, "over", now=T0)
        assert cand.confidence == pytest.approx(1.0)


class TestAICorroboration:
    AI_SPAGHETTI = {"verdict": "suspected_failure", "category": "spaghetti",
                    "confidence": 1.0, "explanation": "strands everywhere"}

    def test_boost_applies_to_matching_category(self):
        t_no, t_yes = FailureTracker(), FailureTracker()
        cv = cv_assessment(T0, signals={"dispersed": 1.0})
        out_no = t_no.update(mk_state(), cv, now=T0)
        out_yes = t_yes.update(mk_state(), cv, ai=dict(self.AI_SPAGHETTI), now=T0)
        # baseline: dispersed 0.6 + telemetry_active 0.15 = 0.75 -> 0.2625
        sp_no = cat(out_no, "spaghetti")
        sp_yes = cat(out_yes, "spaghetti")
        assert sp_no.confidence == pytest.approx(0.35 * 0.75)
        # AI boost adds 0.2 * confidence = 0.2 -> +0.07
        assert sp_yes.confidence == pytest.approx(sp_no.confidence + 0.07)

    def test_boost_scales_with_ai_confidence(self):
        t = FailureTracker()
        ai = dict(self.AI_SPAGHETTI, confidence=0.5)
        out = t.update(mk_state(),
                       cv_assessment(T0, signals={"dispersed": 1.0,
                                                  "motion": 1.0}),
                       ai=ai, now=T0)
        sp = cat(out, "spaghetti")
        # 0.35 * (0.6 dispersed + 0.15 telemetry + 0.1 motion + 0.2*0.5 boost)
        assert sp is not None
        assert sp.confidence == pytest.approx(0.35 * (0.85 + 0.1))

    def test_normal_verdict_no_boost(self):
        t = FailureTracker()
        ai = {"verdict": "normal", "category": "spaghetti", "confidence": 1.0}
        out = t.update(mk_state(), cv_assessment(T0, signals={"dispersed": 1.0}),
                       ai=ai, now=T0)
        # baseline only: 0.35*0.75 = 0.2625 (a suspected verdict would add 0.07)
        sp = cat(out, "spaghetti")
        assert sp.confidence == pytest.approx(0.2625)

    def test_wrong_category_no_boost(self):
        t = FailureTracker()
        ai = {"verdict": "confirmed_failure", "category": "clog", "confidence": 1.0}
        out = t.update(mk_state(), cv_assessment(T0, signals={"dispersed": 1.0}),
                       ai=ai, now=T0)
        sp = cat(out, "spaghetti")
        assert sp.confidence == pytest.approx(0.2625)  # no boost for clog verdict

    def test_boost_does_not_leak_to_other_categories(self):
        t = FailureTracker()
        out = t.update(mk_state(), cv_assessment(T0, signals={"dispersed": 1.0}),
                       ai=dict(self.AI_SPAGHETTI), now=T0)
        assert cat(out, "extrusion_failure") is None
        # but the AI explanation is attached to matching candidates
        sp = cat(out, "spaghetti")
        assert "strands everywhere" in sp.explanation


class TestCategoryGates:
    def test_extrusion_categories_gated_when_not_printing(self):
        t = FailureTracker()
        paused = mk_state(print_state=PrintState.PAUSED)
        cv = cv_assessment(T0, signals={"no_growth": 1.0, "motion": 1.0,
                                        "dispersed": 1.0})
        out = t.update(paused, cv, now=T0)
        out = t.update(paused, cv, now=T0 + 1)  # second obs: spaghetti 0.49
        assert cat(out, "extrusion_failure") is None  # gated -> reinforce 0
        assert cat(out, "partial_extrusion") is None
        assert cat(out, "first_layer") is None
        assert cat(out, "midair_printing") is None
        assert cat(out, "clog") is None
        # spaghetti is NOT extrusion-gated (0.35*0.7 per obs -> 0.49 after two)
        sp = cat(out, "spaghetti")
        assert sp is not None
        assert sp.confidence == pytest.approx(0.49)

    def test_expected_extruding_false_zeroes_extrusion_failure(self):
        t = FailureTracker()
        out = t.update(mk_state(),
                       cv_assessment(T0, signals={"no_growth": 1.0, "motion": 1.0}),
                       expected_extruding=False, now=T0)
        assert cat(out, "extrusion_failure") is None
        # other categories unaffected
        assert cat(t.update(mk_state(),
                            cv_assessment(T0 + 1, signals={"no_growth": 1.0,
                                                            "motion": 1.0}),
                            expected_extruding=True, now=T0 + 1),
                    "extrusion_failure") is not None

    def test_camera_frozen_halved_when_not_printing(self):
        t1 = FailureTracker()
        out = t1.update(mk_state(), cv_assessment(T0, signals={"frozen": 1.0}),
                        now=T0)
        cf = cat(out, "camera_frozen")
        assert cf is not None  # 0.35*0.8 = 0.28
        assert cf.confidence == pytest.approx(0.28)

        t2 = FailureTracker()
        paused = mk_state(print_state=PrintState.PAUSED)
        out2 = t2.update(paused, cv_assessment(T0, signals={"frozen": 1.0}), now=T0)
        cf2 = cat(out2, "camera_frozen")
        assert cf2 is None  # 0.14 < 0.25

    def test_connectivity_halved_when_not_printing(self):
        t = FailureTracker()
        paused = mk_state(print_state=PrintState.PAUSED)
        out = t.update(paused, cv_assessment(T0, signals={"disconnected": 1.0}),
                       now=T0)
        # 0.35 * (0.7*0.5) = 0.1225 < 0.25
        assert cat(out, "connectivity") is None
        # third consecutive observation crosses the cut
        for i in (1, 2):
            out = t.update(paused, cv_assessment(T0 + i, signals={"disconnected": 1.0}),
                           now=T0 + i)
        assert cat(out, "connectivity") is not None

    def test_disconnected_signal_from_missing_state(self):
        t = FailureTracker()
        out = t.update(None, None, now=T0)
        conn = t._trackers.get("connectivity")
        assert conn is not None
        assert conn.score > 0

    def test_offline_machine_state_not_printing(self):
        t = FailureTracker()
        st = mk_state(machine_state=MachineState.OFFLINE)
        out = t.update(st, cv_assessment(T0, signals={"no_growth": 1.0}), now=T0)
        assert cat(out, "extrusion_failure") is None


class TestUnobservableCategories:
    def test_layer_shift_never_emitted_by_update(self):
        t = FailureTracker()
        for i in range(5):
            out = t.update(mk_state(),
                           cv_assessment(T0 + i, signals={"no_growth": 1.0}),
                           now=T0 + i)
        assert cat(out, "layer_shift") is None  # empty weights -> skipped
        assert "layer_shift" in UNOBSERVABLE

    def test_layer_shift_only_via_inject(self):
        t = FailureTracker()
        cand = t.inject("layer_shift", 0.6, "geometry compare", now=T0)
        assert cand.confidence == pytest.approx(0.6)

    def test_warping_explanation_notes_limited_observability(self):
        t = FailureTracker()
        for i in range(3):
            t.update(mk_state(),
                     cv_assessment(T0 + i, signals={"fg_shrink_bottom": 1.0}),
                     now=T0 + i)
        active = t.active()
        w = cat(active, "warping")
        assert w is not None
        assert "limited observability" in w.explanation


class TestTelemetrySignals:
    def test_temp_ok_signal_feeds_clog(self):
        t = FailureTracker()
        st = mk_state()
        st.temps = Temps(nozzle=205.0, nozzle_target=210.0, bed=60.0)
        out = t.update(st, cv_assessment(T0, signals={"partial_growth": 1.0}),
                       now=T0)
        # clog: partial_growth 0.4 + telemetry_active 0.25? no: 0.2 + temp_ok 0.15
        # = 0.75 -> 0.35*0.75 = 0.2625 >= 0.25
        clog = cat(out, "clog")
        assert clog is not None
        assert clog.evidence["signals"]["temp_ok"] == 1.0

    def test_temp_out_of_range_no_temp_ok(self):
        t = FailureTracker()
        st = mk_state()
        st.temps = Temps(nozzle=180.0, nozzle_target=210.0, bed=60.0)
        t.update(st, cv_assessment(T0, signals={"partial_growth": 1.0}), now=T0)
        clog = t._trackers.get("clog")
        assert "temp_ok" not in clog.evidence.get("signals", {})

    def test_partial_growth_band(self):
        t = FailureTracker()
        st = mk_state()
        # NOTE: the app only evaluates growth_rate when fg_area is also present
        # (the check is nested inside the fg_area block in detection.update) —
        # see final report, bug candidate #D1.
        # growth_rate 0.2 -> partial_growth = (0.65-0.2)/0.5 = 0.9
        out = t.update(st, cv_assessment(T0, growth_rate=0.2, fg_area=500,
                                         signals={"motion": 1.0}), now=T0)
        pe = cat(out, "partial_extrusion")
        assert pe is not None
        # 0.35 * (0.5*0.9 + 0.1*1.0 + 0.2) = 0.2625
        assert pe.confidence == pytest.approx(0.35 * (0.45 + 0.1 + 0.2))

    def test_fg_collapse_after_four_frames(self):
        t = FailureTracker()
        st = mk_state()
        out = None
        for i, area in enumerate([1000, 1000, 1000, 300, 300]):
            out = t.update(st, cv_assessment(T0 + i * 10, fg_area=area),
                           now=T0 + i * 10)
        det = cat(out, "detachment")
        assert det is not None  # fg_collapse=1.0 -> 0.35*(0.5+0.2)=0.245 then +0.245
        assert det.evidence["signals"]["fg_collapse"] == 1.0

    def test_no_layer_progress_after_stall(self):
        t = FailureTracker()
        st = mk_state(layer=5)
        # first two updates establish layer tracking with an increment
        t.update(st, None, now=T0)
        st2 = mk_state(layer=6)
        t.update(st2, None, now=T0 + 1)
        # then stall on layer 6 for 300s -> no_layer_progress = 299/600
        out = None
        for i in range(3):
            out = t.update(mk_state(layer=6), None, now=T0 + 300 + i)
        np_ = cat(out, "no_progress")
        assert np_ is not None
        # last update stalled 301s past the layer increment at T0+1
        assert np_.evidence["signals"]["no_layer_progress"] == pytest.approx(
            min(1.0, 301.0 / 600.0), rel=5e-3)


class TestResetAndActive:
    def test_reset_clears_everything(self):
        t = FailureTracker()
        t.update(mk_state(), cv_assessment(T0, signals={"no_growth": 1.0}), now=T0)
        t.inject("connectivity", 0.9, "x", now=T0)
        assert t.active()
        t.reset()
        assert t.active() == []
        assert t._trackers == {}
        assert t._last_layer is None

    def test_active_min_confidence_filter(self):
        t = FailureTracker()
        t.update(mk_state(), cv_assessment(T0, signals={"no_growth": 1.0}), now=T0)
        # extrusion_failure at 0.35*(0.45+0.25 telemetry) = 0.245 single obs...
        # actually first_layer (0.35+0.2+temp? no early_job) and clog (temp_ok
        # from default 205/210 temps) also sit in the 0.1..0.25 band
        assert t.active(min_confidence=0.25) == []
        act = t.active(min_confidence=0.1)
        assert any(c.category == "extrusion_failure" for c in act)
        assert all(c.confidence >= 0.1 for c in act)

    def test_candidates_sorted_by_confidence_desc(self):
        t = FailureTracker()
        for i in range(3):
            out = t.update(mk_state(),
                           cv_assessment(T0 + i, signals={"no_growth": 1.0,
                                                          "motion": 1.0,
                                                          "dispersed": 1.0}),
                           now=T0 + i)
        confs = [c.confidence for c in out]
        assert confs == sorted(confs, reverse=True)