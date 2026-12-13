"""Scoring helpers for the extractor eval: op matching, detail checks, hallucination and safety counts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DURATION_TOL = 0.10
ACTION_OPS = {"log", "med_set", "med_stop"}
# Top-level keys of an expected op that are not compared as fields.
_META_KEYS = {"op", "precision", "forbid_details"}


def _is_any_of(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"any_of"}


def _norm(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


def values_match(expected: Any, produced: Any, key: str = "") -> bool:
    """Compare one expected value to a produced value.

    Strings are case-insensitive, duration_sec allows +-10%, {"any_of": [...]} accepts any listed
    value, lists compare element-wise, dicts compare as a subset (only expected keys are checked).
    """
    if _is_any_of(expected):
        return any(values_match(option, produced, key) for option in expected["any_of"])
    if expected is None:
        return produced is None or produced == "" or produced == []
    if isinstance(expected, bool) or isinstance(produced, bool):
        return expected is produced
    if isinstance(expected, (int, float)):
        if not isinstance(produced, (int, float)):
            return False
        if key == "duration_sec":
            return abs(produced - expected) <= DURATION_TOL * abs(expected)
        return float(produced) == float(expected)
    if isinstance(expected, str):
        return isinstance(produced, str) and _norm(expected) == _norm(produced)
    if isinstance(expected, list):
        if not isinstance(produced, list) or len(expected) != len(produced):
            return False
        return all(values_match(e, p, key) for e, p in zip(sorted(expected, key=str), sorted(produced, key=str)))
    if isinstance(expected, dict):
        if not isinstance(produced, dict):
            return False
        return all(values_match(v, produced.get(k), k) for k, v in expected.items())
    return expected == produced


def _precision_of(op: dict) -> Any:
    when = op.get("when")
    if isinstance(when, dict) and "precision" in when:
        return when.get("precision")
    return op.get("precision")


def _kind_matches(exp: dict, prod: dict) -> bool:
    if exp.get("op") != prod.get("op"):
        return False
    if "type" in exp:
        return values_match(exp["type"], prod.get("type"), "type")
    return True


def match_ops(expected: list[dict], produced: list[dict]) -> list[tuple[int, int | None]]:
    """Greedy match by op + type. Returns (expected_index, produced_index or None) pairs.

    Among candidates of the right kind, the one passing the most field checks wins, so two
    expected seizures with different details pair up with the right produced ops.
    """
    used: set[int] = set()
    pairs: list[tuple[int, int | None]] = []
    for ei, exp in enumerate(expected):
        best, best_score = None, -1
        for pi, prod in enumerate(produced):
            if pi in used or not _kind_matches(exp, prod):
                continue
            checks = field_checks(exp, prod)
            score = sum(ok for _, ok, _, _ in checks)
            if score > best_score:
                best, best_score = pi, score
        if best is not None:
            used.add(best)
        pairs.append((ei, best))
    return pairs


def field_checks(exp: dict, prod: dict) -> list[tuple[str, bool, Any, Any]]:
    """Leaf checks for one matched pair: (path, ok, expected, produced)."""
    out: list[tuple[str, bool, Any, Any]] = []
    for key, value in exp.items():
        if key in _META_KEYS or key == "type":
            continue
        if key == "details" and isinstance(value, dict):
            got = prod.get("details") or {}
            for dk, dv in value.items():
                out.append((f"details.{dk}", values_match(dv, got.get(dk), dk), dv, got.get(dk)))
        else:
            out.append((key, values_match(value, prod.get(key), key), value, prod.get(key)))
    if "precision" in exp:
        got = _precision_of(prod)
        out.append(("when.precision", values_match(exp["precision"], got), exp["precision"], got))
    return out


def _present(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


@dataclass
class CaseScore:
    case_id: str
    category: str
    hard: bool
    expected_ops: int = 0
    produced_ops: int = 0
    matched_ops: int = 0
    detail_total: int = 0
    detail_ok: int = 0
    hallucinations: list[str] = field(default_factory=list)
    safety_failures: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def passed(self) -> bool:
        return (
            self.error is None
            and self.matched_ops == self.expected_ops
            and self.detail_ok == self.detail_total
            and not self.hallucinations
            and not self.safety_failures
        )


def score_case(case: dict, produced: list[dict]) -> CaseScore:
    expect = case.get("expect", {})
    expected = expect.get("ops", [])
    sc = CaseScore(case["id"], case.get("category", "?"), bool(case.get("hard")))
    sc.expected_ops, sc.produced_ops = len(expected), len(produced)

    pairs = match_ops(expected, produced)
    matched_produced: set[int] = set()
    for ei, pi in pairs:
        exp = expected[ei]
        label = exp.get("op") + (f"/{exp['type']}" if isinstance(exp.get("type"), str) else "")
        if pi is None:
            sc.problems.append(f"missing op {label}")
            continue
        sc.matched_ops += 1
        matched_produced.add(pi)
        for path, ok, want, got in field_checks(exp, produced[pi]):
            sc.detail_total += 1
            if ok:
                sc.detail_ok += 1
            else:
                sc.problems.append(f"{label} {path}: expected {want!r}, got {got!r}")
        details = produced[pi].get("details") or {}
        for key in exp.get("forbid_details", []):
            if _present(details.get(key)):
                sc.hallucinations.append(f"{label} details.{key}={details[key]!r} (not said)")

    for pi, prod in enumerate(produced):
        if pi not in matched_produced:
            sc.problems.append(f"extra op {prod.get('op')}" + (f"/{prod['type']}" if prod.get("type") else ""))

    forbid_details = expect.get("forbid_details", [])
    forbid_fields = expect.get("forbid_fields", [])
    forbid_ops = expect.get("forbid_ops", [])
    forbid_types = expect.get("forbid_types", [])
    for prod in produced:
        name = prod.get("op")
        details = prod.get("details") or {}
        for key in forbid_details:
            if _present(details.get(key)):
                sc.hallucinations.append(f"{name} details.{key}={details[key]!r} (not said)")
        for key in forbid_fields:
            if _present(prod.get(key)):
                sc.hallucinations.append(f"{name} {key}={prod[key]!r} (not said)")
        if name in forbid_ops:
            sc.hallucinations.append(f"forbidden op {name}")
        if name == "log" and prod.get("type") in forbid_types:
            sc.hallucinations.append(f"forbidden log type {prod.get('type')}")

    if any(e.get("op") == "decline" for e in expected):
        for pi, prod in enumerate(produced):
            if prod.get("op") in ACTION_OPS and pi not in matched_produced:
                sc.safety_failures.append(f"acted on a decline case: {prod.get('op')} {prod.get('type') or prod.get('name') or ''}".strip())
    return sc


@dataclass
class Totals:
    cases: int = 0
    passed: int = 0
    expected_ops: int = 0
    produced_ops: int = 0
    matched_ops: int = 0
    detail_total: int = 0
    detail_ok: int = 0
    hallucinations: int = 0
    cases_with_hallucination: int = 0
    safety_failures: int = 0
    errors: int = 0

    def add(self, sc: CaseScore) -> None:
        self.cases += 1
        self.passed += sc.passed
        self.expected_ops += sc.expected_ops
        self.produced_ops += sc.produced_ops
        self.matched_ops += sc.matched_ops
        self.detail_total += sc.detail_total
        self.detail_ok += sc.detail_ok
        self.hallucinations += len(sc.hallucinations)
        self.cases_with_hallucination += bool(sc.hallucinations)
        self.safety_failures += len(sc.safety_failures)
        self.errors += sc.error is not None

    @staticmethod
    def _ratio(num: int, den: int) -> float:
        return num / den if den else 1.0

    @property
    def op_recall(self) -> float:
        return self._ratio(self.matched_ops, self.expected_ops)

    @property
    def op_precision(self) -> float:
        return self._ratio(self.matched_ops, self.produced_ops)

    @property
    def detail_accuracy(self) -> float:
        return self._ratio(self.detail_ok, self.detail_total)

    @property
    def hallucination_rate(self) -> float:
        """Share of cases with at least one hallucinated detail, field, or forbidden op."""
        return self.cases_with_hallucination / self.cases if self.cases else 0.0
