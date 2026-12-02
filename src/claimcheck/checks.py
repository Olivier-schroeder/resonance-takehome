"""One check per denial code. Plain, deterministic Python: no LLM.

Each check takes one claim and its payer's rules and returns a `Failure` (reason, fix and the
rule's source) or None. The three checks that need running totals (duplicates, authorization
units left, daily maximum) receive those totals from the engine, so every check stays a pure
function that can be tested on a single toy claim.
"""

import datetime as dt
from dataclasses import dataclass, replace

from claimcheck.rules import DenialCode, PayerRules


@dataclass(frozen=True)
class Claim:
    """One row of the claim stream (see `prepare.claim_stream`)."""

    claim_id: str
    source: str
    agency_id: str
    payer: str
    patient_id: str
    service_code: str
    date_of_service: dt.date
    submitted_date: dt.date
    units: int
    auth_id: str | None
    modifier: str | None
    frequency_code: str
    original_claim_id: str | None
    billed_amount: float
    actual_status: str | None
    actual_code: str | None
    verified_minutes: int | None
    visit_statuses: list[str] | None
    auth_patient_id: str | None
    auth_payer: str | None
    auth_service_code: str | None
    auth_start: dt.date | None
    auth_end: dt.date | None
    units_authorized: int | None
    covering_auth_id: str | None


@dataclass(frozen=True)
class Failure:
    code: DenialCode
    reason: str
    fix: str
    source: str


def billable_units(claim: Claim, rules: PayerRules) -> int:
    """The most units this claim can bill: what verified time supports (if any visit), rounded
    down to the payer's billing increment. Fixes use it, so fixing one rule (D09) never breaks
    another (D10): 293 minutes at Summit support 19 units, but 19 is not whole hours: 16."""
    units = claim.units
    if claim.verified_minutes is not None:
        units = min(units, rules.rounding.allowed_units(claim.verified_minutes))
    increment = rules.billing_increment
    if increment and claim.date_of_service >= increment.effective_from:
        units = units // increment.units * increment.units
    return units


def _auth_fix(claim: Claim) -> str:
    if claim.covering_auth_id and claim.covering_auth_id != claim.auth_id:
        return f"Use authorization {claim.covering_auth_id}, which covers this date."
    return "Request a new authorization before submitting."


# --- Checks on the claim alone --------------------------------------------------------------


def no_verified_visit(claim: Claim, rules: PayerRules) -> Failure | None:  # D01
    if claim.verified_minutes is not None:
        return None
    found = ", ".join(claim.visit_statuses) if claim.visit_statuses else "none recorded"
    return Failure(
        "D01",
        f"No verified EVV visit on {claim.date_of_service} (visits found: {found}).",
        "Get the visit verified in EVV before submitting.",
        rules.evv_required.source,
    )


def units_exceed_verified_time(claim: Claim, rules: PayerRules) -> Failure | None:  # D09
    if claim.verified_minutes is None:
        return None
    allowed = rules.rounding.allowed_units(claim.verified_minutes)
    if claim.units <= allowed:
        return None
    return Failure(
        "D09",
        f"Bills {claim.units} units; {claim.verified_minutes} verified minutes support "
        f"{allowed} ({rules.rounding.method.replace('_', ' ')}).",
        f"Reduce to {billable_units(claim, rules)} units.",
        rules.rounding.source,
    )


def filed_too_late(claim: Claim, rules: PayerRules) -> Failure | None:  # D03
    period = rules.filing_period(claim.date_of_service)
    if period is None:
        return None
    days = (claim.submitted_date - claim.date_of_service).days
    if days <= period.days:
        return None
    return Failure(
        "D03",
        f"Submitted {days} days after the date of service; the limit is {period.days}.",
        "Cannot be fixed by resubmitting: the filing window has closed.",
        period.source,
    )


def wrong_modifier(claim: Claim, rules: PayerRules) -> Failure | None:  # D04
    rule = rules.modifier_rule(claim.service_code, claim.date_of_service)
    if rule is None or claim.modifier == rule.modifier:
        return None
    day = claim.date_of_service.strftime("%A")
    return Failure(
        "D04",
        f"{claim.service_code} on a {day} needs modifier {rule.modifier}; "
        f"the claim has {claim.modifier or 'none'}.",
        f"Change the modifier to {rule.modifier}.",
        rule.source,
    )


def authorization_missing(claim: Claim, rules: PayerRules) -> Failure | None:  # D07
    if claim.auth_id is not None:
        return None
    return Failure(
        "D07",
        "No prior authorization number on the claim.",
        _auth_fix(claim),
        rules.authorization_required.source,
    )


def authorization_invalid(claim: Claim, rules: PayerRules) -> Failure | None:  # D08
    if claim.auth_id is None:
        return None
    if claim.auth_start is None or claim.auth_end is None:
        problem = "is not a known authorization"
    elif (claim.auth_patient_id, claim.auth_payer, claim.auth_service_code) != (
        claim.patient_id,
        claim.payer,
        claim.service_code,
    ):
        problem = "is for another patient, payer or service"
    elif not claim.auth_start <= claim.date_of_service <= claim.auth_end:
        problem = f"covers {claim.auth_start} to {claim.auth_end}, not {claim.date_of_service}"
    else:
        return None
    return Failure(
        "D08",
        f"Authorization {claim.auth_id} {problem}.",
        _auth_fix(claim),
        rules.authorization_required.source,
    )


def not_whole_hours(claim: Claim, rules: PayerRules) -> Failure | None:  # D10
    increment = rules.billing_increment
    if increment is None or claim.date_of_service < increment.effective_from:
        return None
    if claim.units % increment.units == 0:
        return None
    return Failure(
        "D10",
        f"Bills {claim.units} units; this payer accepts only multiples of "
        f"{increment.units} (whole hours) from {increment.effective_from}.",
        f"Bill {billable_units(claim, rules)} units (rounded down: rounding up would bill "
        "unverified time).",
        increment.source,
    )


CLAIM_CHECKS = [
    no_verified_visit,
    units_exceed_verified_time,
    filed_too_late,
    wrong_modifier,
    authorization_missing,
    authorization_invalid,
    not_whole_hours,
]


# --- Checks that need running totals (the engine passes them in) ----------------------------


def duplicate_claim(claim: Claim, rules: PayerRules, earlier: str | None) -> Failure | None:  # D05
    """`earlier`: ID of an earlier claim with the same patient, service, date and payer."""
    if earlier is None or claim.frequency_code != "1":
        return None
    return Failure(
        "D05",
        f"Same patient, service, date and payer as claim {earlier}.",
        f"Do not submit. To correct {earlier}, send a corrected claim "
        f"(frequency 7, original {earlier}).",
        rules.duplicates_denied.source,
    )


def authorization_exhausted(claim: Claim, rules: PayerRules, used: int) -> Failure | None:  # D02
    """`used`: units already paid against this authorization by earlier claims."""
    if claim.units_authorized is None:
        return None
    remaining = claim.units_authorized - used
    if claim.units <= remaining:
        return None
    return Failure(
        "D02",
        f"Authorization {claim.auth_id} has {max(remaining, 0)} of "
        f"{claim.units_authorized} units left; the claim bills {claim.units}.",
        "Ask the payer to add units to the authorization before submitting.",
        rules.authorization_required.source,
    )


def daily_max_exceeded(claim: Claim, rules: PayerRules, paid_today: int) -> Failure | None:  # D06
    """`paid_today`: units already paid for this member on this date of service."""
    cap = rules.daily_unit_max
    if cap is None or paid_today + claim.units <= cap.units:
        return None
    room = max(cap.units - paid_today, 0)
    if paid_today == 0:
        reason = f"Bills {claim.units} units in one day; the daily maximum is {cap.units}."
    else:
        reason = (
            f"Member already has {paid_today} paid units on {claim.date_of_service}; with "
            f"{claim.units} more, the daily maximum of {cap.units} is exceeded."
        )
    return Failure("D06", reason, f"Bill at most {room} units for this date.", cap.source)


# --- One consistent unit figure for all unit-related fixes ----------------------------------

UNIT_CODES = ("D02", "D06", "D09", "D10")


def recommended_units(claim: Claim, rules: PayerRules, auth_used: int, paid_today: int) -> int:
    """The most units this claim can bill without breaking any unit rule: verified time,
    the payer's billing increment, units left on the authorization and room under the daily
    maximum, together. Each check alone suggests its own limit, and those can disagree (e.g.
    36 billed: verified time allows 35, Harbor's daily maximum 32); the claim needs the
    smallest, rounded down to the payer's increment."""
    limits = [billable_units(claim, rules)]
    valid_auth = claim.auth_id is not None and authorization_invalid(claim, rules) is None
    if valid_auth and claim.units_authorized is not None:  # a wrong auth will be replaced anyway
        limits.append(claim.units_authorized - auth_used)
    if rules.daily_unit_max is not None:
        limits.append(rules.daily_unit_max.units - paid_today)
    units = max(min(limits), 0)
    increment = rules.billing_increment
    if increment and claim.date_of_service >= increment.effective_from:
        units = units // increment.units * increment.units
    return units


def with_consistent_unit_fixes(failures: list[Failure], units: int) -> list[Failure]:
    """Rewrite the fix of every unit-related failure to name the same number of units."""
    if not any(f.code in UNIT_CODES for f in failures):
        return failures
    fixes = {
        "D09": f"Reduce to {units} units (the most every unit rule allows together).",
        "D10": f"Bill {units} units (whole hours, rounded down; the most every unit rule allows).",
        "D06": f"Bill {units} units for this date (the most every unit rule allows together).",
        "D02": (
            f"Bill {units} units now and ask the payer to add units for the rest."
            if units > 0
            else "No units left: ask the payer to add units before submitting."
        ),
    }
    return [replace(f, fix=fixes[f.code]) if f.code in fixes else f for f in failures]
