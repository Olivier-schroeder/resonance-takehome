"""Payer rules: the schema for `config/rules.yaml` and the helpers that interpret it.

Every setting carries its `source`, so each denial the engine predicts can cite where the rule
comes from. The schema is strict (unknown keys and bad values are rejected): this is the
guardrail for any proposed rule change, including the LLM-drafted ones in a later step.
"""

import datetime as dt
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "rules.yaml"

DenialCode = Literal["D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10"]
DENIAL_CODES: list[DenialCode] = [
    "D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10",
]  # fmt: skip


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Requirement(Strict):
    """A rule with no parameters (e.g. 'a verified EVV visit is required')."""

    source: str


class Rounding(Strict):
    """How verified minutes convert to billable 15-minute units."""

    method: Literal["eight_minute_rule", "complete_units_only"]
    source: str

    def allowed_units(self, minutes: int) -> int:
        full, rest = divmod(minutes, 15)
        if self.method == "eight_minute_rule":  # 8+ leftover minutes may be billed as a unit
            return full + (1 if rest >= 8 else 0)
        return full


class FilingPeriod(Strict):
    """From this date of service on, claims must be received within `days` days."""

    effective_from: dt.date
    days: int
    source: str


class ModifierRule(Strict):
    service_code: str
    modifier: str
    days: Literal["all", "weekdays", "weekends"]
    effective_from: dt.date | None = None
    effective_until: dt.date | None = None
    source: str

    def applies(self, service_code: str, date_of_service: dt.date) -> bool:
        weekend = date_of_service.weekday() >= 5  # Saturday or Sunday
        return (
            service_code == self.service_code
            and (self.effective_from is None or date_of_service >= self.effective_from)
            and (self.effective_until is None or date_of_service <= self.effective_until)
            and (
                self.days == "all"
                or (self.days == "weekends" and weekend)
                or (self.days == "weekdays" and not weekend)
            )
        )


class DailyMax(Strict):
    units: int
    source: str


class BillingIncrement(Strict):
    """Units must be a multiple of `units` (e.g. 4 = whole hours) from a date of service on."""

    units: int
    effective_from: dt.date
    documented: bool  # False = inferred from denial remarks, not found in any document
    source: str


class Priority(Strict):
    """Which code the payer reports when a claim breaks several rules (first = reported)."""

    order: list[DenialCode]
    source: str

    @field_validator("order")
    @classmethod
    def every_code_once(cls, order: list[DenialCode]) -> list[DenialCode]:
        if sorted(order) != DENIAL_CODES:
            raise ValueError("priority must list every denial code exactly once")
        return order


class PayerRules(Strict):
    name: str
    evv_required: Requirement
    authorization_required: Requirement
    duplicates_denied: Requirement
    rounding: Rounding
    timely_filing: list[FilingPeriod]  # empty = no limit
    modifiers: list[ModifierRule]
    daily_unit_max: DailyMax | None
    billing_increment: BillingIncrement | None
    priority: Priority

    def filing_period(self, date_of_service: dt.date) -> FilingPeriod | None:
        """The filing limit in force for this date of service (None = no limit)."""
        in_force = [p for p in self.timely_filing if p.effective_from <= date_of_service]
        return max(in_force, key=lambda p: p.effective_from, default=None)

    def modifier_rule(self, service_code: str, date_of_service: dt.date) -> ModifierRule | None:
        """The modifier rule for this service and date (None = no modifier required)."""
        return next((m for m in self.modifiers if m.applies(service_code, date_of_service)), None)


class RuleSet(Strict):
    payers: dict[str, PayerRules]


def load_rules(path: Path = RULES_PATH) -> RuleSet:
    return RuleSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
