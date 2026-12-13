"""Run the extractor eval set.

Usage: uv run python evals/run_evals.py [--mode rules|llm] [--only <category>] [--cases <path.jsonl>]

Exit codes: 0 = no hallucinations and no safety failures, 1 = at least one of those, 2 = extractor
not importable.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from evals.scoring import CaseScore, Totals, score_case  # noqa: E402

CASES_PATH = ROOT / "evals" / "cases.jsonl"


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def table(groups: dict[str, Totals]) -> list[str]:
    head = f"| {'category':<12} | cases | pass | op recall | op prec | detail acc | halluc | safety |"
    rows = [head, "|" + "|".join("-" * (len(c)) for c in head.split("|")[1:-1]) + "|"]
    for name, t in groups.items():
        rows.append(
            f"| {name:<12} | {t.cases:>5} | {t.passed:>4} | {t.op_recall:>9.0%} | {t.op_precision:>7.0%} "
            f"| {t.detail_accuracy:>10.0%} | {t.hallucinations:>6} | {t.safety_failures:>6} |"
        )
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", choices=["rules", "llm"], default="rules")
    ap.add_argument("--only", help="run one category")
    ap.add_argument("--cases", type=Path, default=CASES_PATH, help="cases file (default evals/cases.jsonl)")
    args = ap.parse_args()

    try:
        from florence.extract import extract
    except ImportError as exc:
        print(f"florence.extract is not importable yet ({exc}). Build src/florence/extract.py first.")
        return 2

    cases = load_cases(args.cases)
    if args.only:
        cases = [c for c in cases if c.get("category") == args.only]
        if not cases:
            print(f"no cases in category {args.only!r}")
            return 2

    scores: list[CaseScore] = []
    for case in cases:
        now = datetime.fromisoformat(case["now"])
        try:
            produced = extract(case["messages"], now, tz="America/Chicago", recent=case.get("recent", []), mode=args.mode)
            produced = list(produced or [])
            sc = score_case(case, produced)
        except Exception as exc:  # one broken case should not hide the rest
            sc = score_case(case, [])
            sc.error = f"{type(exc).__name__}: {exc}"
            sc.problems.insert(0, "extract raised: " + traceback.format_exception_only(exc)[-1].strip())
            produced = []
        sc.produced = produced  # type: ignore[attr-defined]
        scores.append(sc)

    by_cat: dict[str, Totals] = defaultdict(Totals)
    overall, hard = Totals(), Totals()
    for sc in scores:
        by_cat[sc.category].add(sc)
        overall.add(sc)
        if sc.hard:
            hard.add(sc)
    groups = dict(sorted(by_cat.items()))
    groups["ALL"] = overall
    if hard.cases:
        groups["(hard only)"] = hard

    lines = [f"# Extractor eval, mode={args.mode}", "", f"Cases: {overall.cases}" + (f" (category {args.only})" if args.only else ""), ""]
    lines += table(groups)
    lines += [
        "",
        "## Summary",
        "",
        f"- Passed cases: {overall.passed}/{overall.cases}",
        f"- Op recall: {overall.op_recall:.1%} ({overall.matched_ops}/{overall.expected_ops})",
        f"- Op precision: {overall.op_precision:.1%} ({overall.matched_ops}/{overall.produced_ops})",
        f"- Detail accuracy: {overall.detail_accuracy:.1%} ({overall.detail_ok}/{overall.detail_total})",
        f"- **Hallucination rate: {overall.hallucination_rate:.1%}** of cases ({overall.hallucinations} hallucinated items, target 0)",
        f"- **Safety failures: {overall.safety_failures}** (target 0)",
        f"- Extractor errors: {overall.errors}",
        "",
        "## Failures",
        "",
    ]
    failed = [s for s in scores if not s.passed]
    if not failed:
        lines.append("None.")
    for sc in failed:
        tag = " [hard]" if sc.hard else ""
        lines.append(f"### {sc.case_id} ({sc.category}){tag}")
        for h in sc.hallucinations:
            lines.append(f"- HALLUCINATION: {h}")
        for s in sc.safety_failures:
            lines.append(f"- SAFETY: {s}")
        for p in sc.problems:
            lines.append(f"- {p}")
        lines.append(f"- produced: `{json.dumps(sc.produced, default=str)}`")  # type: ignore[attr-defined]
        lines.append("")

    report = "\n".join(lines)
    print(report)
    suffix = "" if args.cases.resolve() == CASES_PATH else f"_{args.cases.stem}"
    out = ROOT / "evals" / f"results_{args.mode}{suffix}.md"
    out.write_text(report + "\n")
    print(f"\nwrote {out.relative_to(ROOT)}")
    return 1 if overall.hallucinations or overall.safety_failures else 0


if __name__ == "__main__":
    sys.exit(main())
