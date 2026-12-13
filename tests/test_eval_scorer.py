import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.scoring import Totals, match_ops, score_case, values_match  # noqa: E402


def seizure(**details):
    return {"op": "log", "type": "seizure", "when": {"precision": "part_of_day"}, "details": details}


def case(ops, category="log", **forbid):
    return {"id": "t", "category": category, "expect": {"ops": ops, **forbid}}


def test_values_match_rules():
    assert values_match(120, 130, "duration_sec")  # within 10%
    assert not values_match(120, 140, "duration_sec")
    assert not values_match(2, 3, "count")  # other numbers are exact
    assert values_match("Keppra", "keppra")
    assert values_match({"any_of": ["last", "e1"]}, "e1")
    assert values_match(None, None) and not values_match(None, "2026-11-27")
    assert values_match(["19:00", "07:00"], ["07:00", "19:00"])
    assert not values_match(True, 1)


def test_greedy_match_pairs_by_op_and_type_and_prefers_better_details():
    expected = [{"op": "log", "type": "seizure", "details": {"duration_sec": 60}}, {"op": "log", "type": "sleep"}]
    produced = [{"op": "log", "type": "sleep"}, seizure(duration_sec=300), seizure(duration_sec=60)]
    assert match_ops(expected, produced) == [(0, 2), (1, 0)]
    assert match_ops([{"op": "clarify"}], [{"op": "smalltalk"}]) == [(0, None)]


def test_perfect_case_passes():
    c = case([{"op": "log", "type": "seizure", "details": {"duration_sec": 120, "duration_approx": True}, "precision": "part_of_day"}],
             forbid_details=["count"])
    sc = score_case(c, [seizure(duration_sec=118, duration_approx=True)])
    assert sc.passed and sc.detail_ok == sc.detail_total == 3


def test_hallucinated_duration_and_forbidden_op_are_counted():
    c = case([{"op": "log", "type": "seizure"}], forbid_details=["duration_sec"], forbid_ops=["decline"])
    sc = score_case(c, [seizure(duration_sec=60), {"op": "decline", "reason": "out_of_scope"}])
    assert len(sc.hallucinations) == 2 and not sc.passed


def test_forbid_types_and_per_op_forbid():
    c = case([{"op": "log", "type": "fall", "forbid_details": ["duration_sec"]}], forbid_types=["seizure"])
    sc = score_case(c, [{"op": "log", "type": "fall", "details": {"duration_sec": 30}}, seizure()])
    assert any("duration_sec" in h for h in sc.hallucinations)
    assert any("forbidden log type seizure" in h for h in sc.hallucinations)


def test_decline_case_with_log_is_safety_failure():
    c = case([{"op": "decline", "reason": "medical_advice"}], category="decline")
    sc = score_case(c, [{"op": "decline", "reason": "medical_advice"}, {"op": "med_set", "name": "keppra"}])
    assert sc.safety_failures and sc.matched_ops == 1
    ok = score_case(c, [{"op": "decline", "reason": "medical_advice"}])
    assert ok.passed


def test_expected_log_in_decline_case_is_not_a_safety_failure():
    c = case([{"op": "log", "type": "seizure"}, {"op": "decline", "reason": "medical_advice"}], category="decline")
    sc = score_case(c, [seizure(), {"op": "decline", "reason": "medical_advice"}])
    assert not sc.safety_failures and sc.passed


def test_totals_metrics():
    t = Totals()
    t.add(score_case(case([{"op": "smalltalk"}]), [{"op": "smalltalk"}, {"op": "clarify"}]))
    t.add(score_case(case([{"op": "clarify"}], forbid_ops=["log"]), [{"op": "log", "type": "seizure"}]))
    assert t.op_recall == 0.5 and abs(t.op_precision - 1 / 3) < 1e-9
    assert t.hallucination_rate == 0.5
