"""The rules file: it loads, its helpers mean what the payer documents say, and the schema
rejects malformed rules (the guardrail for any proposed rule change)."""

import datetime as dt
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from claimcheck.rules import RULES_PATH, Rounding, RuleSet, load_rules

RULES = load_rules()


@pytest.mark.parametrize(
    ("method", "minutes", "units"),
    [
        ("eight_minute_rule", 120, 8),
        ("eight_minute_rule", 127, 8),  # 7 leftover minutes: not billable
        ("eight_minute_rule", 128, 9),  # 8 leftover minutes: one more unit
        ("complete_units_only", 128, 8),
        ("complete_units_only", 134, 8),
        ("complete_units_only", 135, 9),
    ],
)
def test_rounding(method: Any, minutes: int, units: int) -> None:
    assert Rounding(method=method, source="test").allowed_units(minutes) == units


def test_northwind_filing_limit_extends_from_august() -> None:
    northwind = RULES.payers["PY01"]
    assert northwind.filing_period(dt.date(2026, 7, 31)).days == 30  # type: ignore[union-attr]
    assert northwind.filing_period(dt.date(2026, 8, 1)).days == 45  # type: ignore[union-attr]
    assert RULES.payers["PY02"].filing_period(dt.date(2026, 8, 1)) is None  # Harbor: no limit


@pytest.mark.parametrize(
    ("date_of_service", "expected"),
    [
        (dt.date(2026, 8, 29), "U2"),  # Saturday, before the bulletin
        (dt.date(2026, 9, 5), "U3"),  # Saturday, after the bulletin
        (dt.date(2026, 9, 7), "U2"),  # Monday
    ],
)
def test_harbor_weekend_modifier(date_of_service: dt.date, expected: str) -> None:
    rule = RULES.payers["PY02"].modifier_rule("T1019", date_of_service)
    assert rule is not None
    assert rule.modifier == expected


def test_no_modifier_rule_for_other_services_or_payers() -> None:
    assert RULES.payers["PY02"].modifier_rule("T1005", dt.date(2026, 9, 5)) is None
    assert RULES.payers["PY01"].modifier_rule("T1019", dt.date(2026, 9, 5)) is None


def _raw_rules() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    return data


def test_schema_rejects_unknown_keys() -> None:
    data = _raw_rules()
    data["payers"]["PY01"]["auto_approve"] = True
    with pytest.raises(ValidationError):
        RuleSet.model_validate(data)


def test_schema_rejects_a_priority_that_drops_a_code() -> None:
    data = _raw_rules()
    data["payers"]["PY01"]["priority"]["order"].remove("D05")
    with pytest.raises(ValidationError):
        RuleSet.model_validate(data)


def test_schema_rejects_an_unknown_rounding_method() -> None:
    data = _raw_rules()
    data["payers"]["PY01"]["rounding"]["method"] = "round_up"
    with pytest.raises(ValidationError):
        RuleSet.model_validate(data)


def test_every_rule_cites_a_source() -> None:
    for payer in RULES.payers.values():
        assert payer.rounding.source
        assert payer.priority.source
        assert all(p.source for p in payer.timely_filing)
        assert all(m.source for m in payer.modifiers)
