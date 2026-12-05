"""The scheduler-facing entry point: rank caregivers for one visit.

ranking = rank_caregivers(data, "P00026", start, end)
ranking.candidates  # best first: caregiver, score 0-100, score parts, flags
ranking.excluded    # everyone else, with every hard rule they fail

Who may cover can also be decided upstream (`allowed`, e.g. from `shifts.eligibility`): then
shiftmatch only scores those, and its own rules just explain the exclusions. Any caregiver
the two disagree on is listed in `ranking.disagreements`, never silently resolved.
"""

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field

from shiftmatch.config import Settings, load_settings
from shiftmatch.eligibility import NEGOTIABLE_RULES, Shift, check
from shiftmatch.load import Data, OpenShift, Visit
from shiftmatch.score import score_parts, total


@dataclass(frozen=True)
class Candidate:
    caregiver_id: str
    name: str
    score: float
    parts: dict[str, float]
    flags: list[str]  # e.g. needs_overtime_approval, text_first
    distance_km: float
    visits_together: int


@dataclass(frozen=True)
class Excluded:
    caregiver_id: str
    rules: list[str]  # rule names, e.g. ["distance", "availability"]
    reasons: list[str]  # human-readable detail, one per rule


@dataclass(frozen=True)
class Ranking:
    candidates: list[Candidate]
    excluded: list[Excluded]
    disagreements: list[str] = field(default_factory=list)  # upstream vs shiftmatch rules

    def near_misses(self) -> list[Excluded]:
        """Caregivers who fail exactly one rule a coordinator could work around
        (availability, a clash, distance, hours): the options to escalate if nobody fits."""
        return [e for e in self.excluded if len(e.rules) == 1 and e.rules[0] in NEGOTIABLE_RULES]


def pool_acceptance_rate(data: Data) -> float:
    offers = sum(c.offers_90d for c in data.caregivers.values())
    accepted = sum(c.accepted_90d for c in data.caregivers.values())
    return accepted / offers if offers else 0.0


def rank_caregivers(
    data: Data,
    patient_id: str,
    start: dt.datetime,
    end: dt.datetime,
    location: tuple[float, float] | None = None,
    exclude: frozenset[str] = frozenset(),
    now: dt.datetime | None = None,
    settings: Settings | None = None,
    allowed: frozenset[str] | None = None,
) -> Ranking:
    """Rank caregivers for a visit; `location` defaults to the patient's home.

    `allowed`: caregivers an upstream eligibility step says may cover. If None, shiftmatch's
    own hard rules decide.
    """
    settings = settings or load_settings()
    patient = data.patients[patient_id]
    shift = Shift(patient, start, end, location or patient.home, exclude)

    visits_by_cg: dict[str, list[Visit]] = defaultdict(list)
    for v in data.schedule:
        visits_by_cg[v.caregiver_id].append(v)
    homes = {pid: p.home for pid, p in data.patients.items()}
    pool_rate = pool_acceptance_rate(data)

    candidates, excluded, disagreements = [], [], []
    for cg in data.caregivers.values():
        chk = check(cg, shift, visits_by_cg[cg.caregiver_id], homes, settings.policy)
        passes = not chk.failures
        may_cover = passes if allowed is None else cg.caregiver_id in allowed
        if may_cover != passes:
            disagreements.append(cg.caregiver_id)
        if not may_cover:
            failures = chk.failures or [("upstream", "excluded by the eligibility step")]
            rules = [rule for rule, _ in failures]
            reasons = [detail for _, detail in failures]
            excluded.append(Excluded(cg.caregiver_id, rules, reasons))
            continue
        together = data.visit_counts.get((cg.caregiver_id, patient_id), 0)
        parts = score_parts(
            cg, shift, chk, together, pool_rate, settings.policy.max_distance_km, now,
            settings.scoring,
        )  # fmt: skip
        flags = []
        if chk.needs_overtime_approval:
            flags.append("needs_overtime_approval")
        if cg.availability.text_first:
            flags.append("text_first")
        candidates.append(
            Candidate(
                caregiver_id=cg.caregiver_id,
                name=cg.name,
                score=round(total(parts, settings.scoring), 1),
                parts={k: round(v, 3) for k, v in parts.items()},
                flags=flags,
                distance_km=round(chk.distance_km, 1),
                visits_together=together,
            )
        )
    candidates.sort(key=lambda c: (-c.score, c.caregiver_id))  # id breaks ties: deterministic
    return Ranking(candidates, excluded, disagreements)


def rank_open_shift(
    data: Data,
    shift: OpenShift,
    settings: Settings | None = None,
    allowed: frozenset[str] | None = None,
) -> Ranking:
    """An open shift: exclude whoever called out; urgency measured from the call-out time."""
    return rank_caregivers(
        data,
        shift.patient_id,
        shift.start,
        shift.end,
        exclude=frozenset({shift.original_caregiver_id}),
        now=shift.reported_at,
        settings=settings,
        allowed=allowed,
    )
