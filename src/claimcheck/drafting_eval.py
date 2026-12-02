"""Does the LLM draft the right rules? Four cases with a known right answer.

1. Northwind bulletin 2026-07: start from the rules without the 45-day period; the LLM must
   add it back from the bulletin.
2. Harbor notice 2026-08: start from "T1019 always needs U2"; the LLM must add U3 on weekends
   from 1 September *and* end the old rule (no overlap).
3. Summit amendment 3 (test document): the inferred whole-hours rule must become documented.
4. Northwind portal notice (test document): no rule change at all.

Answers are compared by behaviour, not wording: for every service and date in the window,
the required modifier and the filing limit must match, as must the other settings. So an
equivalent proposal phrased differently still counts as right.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claimcheck.drafting import CACHE_DIR, draft
from claimcheck.ingest import RAW_DIR
from claimcheck.markdown import table
from claimcheck.review import SERVICE_CODES, WINDOW, _days, review
from claimcheck.rules import ModifierRule, PayerRules, RuleSet

FIXTURES = RAW_DIR.parents[1] / "tests" / "fixtures" / "documents"
PAYER_DOCS = RAW_DIR / "payers"


@dataclass(frozen=True)
class Case:
    name: str
    payer_id: str
    document: Path
    base: PayerRules  # the rules before the document
    expected: PayerRules  # the rules after it (our hand-written answer)


@dataclass(frozen=True)
class CaseResult:
    case: Case
    correct: bool
    checks_passed: bool
    differences: list[str]
    from_cache: bool
    model: str


def behaviour(rules: PayerRules) -> dict[str, Any]:
    """What the rules do, independent of how they are written."""
    modifiers = {
        (service, day): (rule.modifier if (rule := rules.modifier_rule(service, day)) else None)
        for service in SERVICE_CODES
        for day in _days(*WINDOW)
    }
    filing = {
        day: (period.days if (period := rules.filing_period(day)) else None)
        for day in _days(*WINDOW)
    }
    increment = rules.billing_increment
    return {
        "modifiers": modifiers,
        "timely_filing": filing,
        "rounding": rules.rounding.method,
        "daily_unit_max": rules.daily_unit_max.units if rules.daily_unit_max else None,
        "billing_increment": (
            (increment.units, increment.effective_from, increment.documented) if increment else None
        ),
        "priority": rules.priority.order,
    }


def differences(expected: PayerRules, actual: PayerRules) -> list[str]:
    want, got = behaviour(expected), behaviour(actual)
    out = []
    for name in want:
        if want[name] == got[name]:
            continue
        if isinstance(want[name], dict):
            wrong = [k for k in want[name] if want[name][k] != got[name][k]]
            out.append(f"{name}: differs on {len(wrong)} service-days, first {wrong[0]}")
        else:
            out.append(f"{name}: expected {want[name]}, got {got[name]}")
    return out


def cases(rules: RuleSet) -> list[Case]:
    northwind, harbor, summit = (rules.payers[p] for p in ("PY01", "PY02", "PY03"))
    before_bulletin = [p for p in northwind.timely_filing if p.days == 30]
    always_u2 = ModifierRule(
        service_code="T1019",
        modifier="U2",
        days="all",
        source="Harbor billing guide, Modifiers (T1019 needs U2)",
    )
    if summit.billing_increment is None:
        raise ValueError("expected Summit's whole-hours rule in rules.yaml")
    documented = summit.billing_increment.model_copy(update={"documented": True})
    return [
        Case(
            "Northwind bulletin: 45-day filing from 1 Aug",
            "PY01",
            PAYER_DOCS / "PY01_northwind_bulletin_2026-07.md",
            northwind.model_copy(update={"timely_filing": before_bulletin}),
            northwind,
        ),
        Case(
            "Harbor notice: U3 on weekends from 1 Sep",
            "PY02",
            PAYER_DOCS / "PY02_harbor_bulletin_2026-08.md",
            harbor.model_copy(update={"modifiers": [always_u2]}),
            harbor,
        ),
        Case(
            "Summit amendment 3 (test document): whole hours becomes documented",
            "PY03",
            FIXTURES / "PY03_summit_contract_amendment_3.md",
            summit,
            summit.model_copy(update={"billing_increment": documented}),
        ),
        Case(
            "Northwind portal notice (test document): no rule change",
            "PY01",
            FIXTURES / "PY01_northwind_notice_2026-10.md",
            northwind,
            northwind,
        ),
    ]


def run_case(case: Case, refresh: bool = False, cache_dir: Path = CACHE_DIR) -> CaseResult:
    text = case.document.read_text(encoding="utf-8")
    d = draft(case.document.name, text, case.base, refresh=refresh, cache_dir=cache_dir)
    r = review(case.payer_id, case.document.name, text, d, case.base)
    diffs = differences(case.expected, d.proposal.proposed_rules)
    return CaseResult(case, not diffs, r.passed, diffs, d.from_cache, d.model)


def render(results: list[CaseResult]) -> str:
    right = sum(r.correct and r.checks_passed for r in results)
    rows = [
        [
            r.case.name,
            "right" if r.correct else "WRONG",
            "pass" if r.checks_passed else "FAIL",
            "; ".join(r.differences) or "-",
        ]
        for r in results
    ]
    model = results[0].model if results else "-"
    return (
        "\n\n".join(
            [
                "# Rule-drafting evaluation",
                "Generated by `uv run claimcheck eval-drafting`. Do not edit by hand.",
                f"**{right} of {len(results)} cases right** (same behaviour as the hand-written "
                f"rules on every service and date in {WINDOW[0]} to {WINDOW[1]}, and all "
                f"plain-code checks passed). Model: {model}.",
                table(["Case", "Rules", "Checks", "Differences"], rows),
                "Cases 3 and 4 use test documents written for this project "
                "(`tests/fixtures/documents/`); cases 1 and 2 use the payer bulletins in the "
                "data pack, starting from the rules as they were before each bulletin.",
            ]
        )
        + "\n"
    )
