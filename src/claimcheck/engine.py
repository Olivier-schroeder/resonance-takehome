"""The claim check: walk the claim stream in submission order, run every check on each claim,
and report what the payer is expected to do.

- Every failed rule is reported (so the biller can fix everything at once); the predicted
  denial code is the failure ranked first in that payer's priority order.
- Running totals (claims seen, authorization units used, units paid per member per day) are
  updated after each claim: with the actual outcome for a past claim, with the predicted
  outcome for a claim to check. A claim's own actual outcome is never used for its verdict.
"""

import datetime as dt
from dataclasses import dataclass, field

import polars as pl

from claimcheck import checks
from claimcheck.checks import Claim, Failure
from claimcheck.rules import PayerRules, RuleSet

DuplicateKey = tuple[str, str, dt.date, str]  # patient, service, date of service, payer
DayKey = tuple[str, str, dt.date]  # payer, patient, date of service


@dataclass(frozen=True)
class Verdict:
    claim: Claim
    status: str  # "paid" or "denied"
    denial_code: str | None
    failures: list[Failure]
    needs_review: bool
    review_reason: str | None


@dataclass
class RunningTotals:
    first_claim: dict[DuplicateKey, str] = field(default_factory=dict)
    auth_units_paid: dict[str, int] = field(default_factory=dict)
    units_paid_per_day: dict[DayKey, int] = field(default_factory=dict)

    def units_so_far(self, claim: Claim) -> tuple[int, int]:
        """(units already paid on this claim's authorization, units already paid for this
        member on this date)."""
        day = (claim.payer, claim.patient_id, claim.date_of_service)
        used = self.auth_units_paid.get(claim.auth_id, 0) if claim.auth_id else 0
        return used, self.units_paid_per_day.get(day, 0)

    def failures(self, claim: Claim, rules: PayerRules) -> list[Failure | None]:
        key = (claim.patient_id, claim.service_code, claim.date_of_service, claim.payer)
        used, paid_today = self.units_so_far(claim)
        return [
            checks.duplicate_claim(claim, rules, self.first_claim.get(key)),
            checks.authorization_exhausted(claim, rules, used),
            checks.daily_max_exceeded(claim, rules, paid_today),
        ]

    def record(self, claim: Claim, paid: bool) -> None:
        key = (claim.patient_id, claim.service_code, claim.date_of_service, claim.payer)
        self.first_claim.setdefault(key, claim.claim_id)  # submitted, whatever the outcome
        if paid:
            if claim.auth_id:
                self.auth_units_paid[claim.auth_id] = (
                    self.auth_units_paid.get(claim.auth_id, 0) + claim.units
                )
            day = (claim.payer, claim.patient_id, claim.date_of_service)
            self.units_paid_per_day[day] = self.units_paid_per_day.get(day, 0) + claim.units


def _review(claim: Claim, failures: list[Failure], rules: PayerRules) -> str | None:
    """Cases a person should look at: the engine's answer rests on untested ground."""
    if claim.frequency_code == "7":
        return "Corrected claim: the history has none, so this handling is untested."
    increment = rules.billing_increment
    if increment and not increment.documented and any(f.code == "D10" for f in failures):
        return "Relies on an undocumented payer rule; confirm it with the payer."
    return None


def decide(claim: Claim, rules: PayerRules, failures: list[Failure]) -> Verdict:
    order = rules.priority.order
    reported = min(failures, key=lambda f: order.index(f.code)) if failures else None
    failures = sorted(failures, key=lambda f: order.index(f.code))
    review = _review(claim, failures, rules)
    return Verdict(
        claim=claim,
        status="denied" if reported else "paid",
        denial_code=reported.code if reported else None,
        failures=failures,
        needs_review=review is not None,
        review_reason=review,
    )


def run(stream: pl.DataFrame, rules: RuleSet) -> list[Verdict]:
    totals = RunningTotals()
    verdicts = []
    for row in stream.iter_rows(named=True):
        claim = Claim(**row)
        payer = rules.payers[claim.payer]
        found = [check(claim, payer) for check in checks.CLAIM_CHECKS]
        found += totals.failures(claim, payer)
        failures = [f for f in found if f is not None]
        # All unit fixes name one number, so following one fix never breaks another rule.
        units = checks.recommended_units(claim, payer, *totals.units_so_far(claim))
        verdict = decide(claim, payer, checks.with_consistent_unit_fixes(failures, units))
        # Only now may the claim's own outcome be used, and only for later claims.
        paid = (
            claim.actual_status == "paid" if claim.source == "history" else verdict.status == "paid"
        )
        totals.record(claim, paid)
        verdicts.append(verdict)
    return verdicts


def to_frame(verdicts: list[Verdict]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "claim_id": v.claim.claim_id,
                "source": v.claim.source,
                "payer": v.claim.payer,
                "agency_id": v.claim.agency_id,
                "patient_id": v.claim.patient_id,
                "service_code": v.claim.service_code,
                "date_of_service": v.claim.date_of_service,
                "submitted_date": v.claim.submitted_date,
                "units": v.claim.units,
                "billed_amount": v.claim.billed_amount,
                "status": v.status,
                "denial_code": v.denial_code,
                "failed_rules": ",".join(f.code for f in v.failures),
                "reasons": " | ".join(f.reason for f in v.failures),
                "fixes": " | ".join(f.fix for f in v.failures),
                "sources": " | ".join(f.source for f in v.failures),
                "needs_review": v.needs_review,
                "review_reason": v.review_reason,
                "actual_status": v.claim.actual_status,
                "actual_code": v.claim.actual_code,
            }
            for v in verdicts
        ],
        infer_schema_length=None,  # early rows have no review reason: look at all rows
    )
