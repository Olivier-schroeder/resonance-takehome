"""Soft score (0-100) for caregivers who pass the hard rules.

Score = 100 x weighted mean of parts, each in [0, 1]. Weights live in config and are
judgement calls: the history has 90-day totals only, so they cannot be fitted to outcomes.
"""

import datetime as dt
import math

from shiftmatch.config import Scoring
from shiftmatch.eligibility import Check, Shift
from shiftmatch.load import Caregiver


def clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def continuity(visits_together: int, full: int) -> float:
    """Log scale: the first few visits matter most; `full` visits (about weekly) score 1."""
    return clamp(math.log1p(visits_together) / math.log1p(full))


def acceptance(cg: Caregiver, pool_rate: float, prior_strength: float) -> float:
    """Share of offers accepted, pulled toward the pool's rate when there are few offers.

    e.g. 1 of 1 accepted is not 100%: with prior_strength 10 and pool rate 0.7 it is
    (1 + 7) / (1 + 10) = 0.73.
    """
    return (cg.accepted_90d + prior_strength * pool_rate) / (cg.offers_90d + prior_strength)


def no_shows(cg: Caregiver, max_rate: float) -> float:
    """1 with no no-shows; 0 at `max_rate` no-shows per accepted offer or worse."""
    rate = cg.no_shows_90d / max(cg.accepted_90d, 1)
    return clamp(1 - rate / max_rate)


def responsiveness(cg: Caregiver, shift: Shift, now: dt.datetime | None, cfg: Scoring) -> float:
    """Median reply time against the time left before the shift starts.

    A 35-minute replier is fine for a shift 4 hours away but poor for one in 30 minutes.
    """
    cap = cfg.response_cap_max_minutes
    if now is not None:
        lead = (shift.start - now).total_seconds() / 60
        cap = max(cfg.response_cap_min_minutes, min(cap, lead))
    return clamp(1 - cg.median_response_minutes / cap)


def gender_preference(cg: Caregiver, shift: Shift) -> float:
    p = shift.patient
    return 1.0 if p.gender_rule != "prefers" or cg.gender == p.gender else 0.0


def score_parts(
    cg: Caregiver,
    shift: Shift,
    chk: Check,
    visits_together: int,
    pool_rate: float,
    max_distance_km: float,
    now: dt.datetime | None,
    cfg: Scoring,
) -> dict[str, float]:
    return {
        "continuity": continuity(visits_together, cfg.continuity_full_visits),
        "acceptance": acceptance(cg, pool_rate, cfg.acceptance_prior_strength),
        "no_shows": no_shows(cg, cfg.max_no_show_rate),
        "responsiveness": responsiveness(cg, shift, now, cfg),
        "distance": clamp(1 - chk.distance_km / max_distance_km),
        "gender_preference": gender_preference(cg, shift),
        "hours_headroom": clamp(1 - chk.weekly_hours_after / cg.max_weekly_hours),
    }


def total(parts: dict[str, float], cfg: Scoring) -> float:
    weights: dict[str, float] = cfg.weights.model_dump()
    return 100 * sum(weights[k] * v for k, v in parts.items()) / sum(weights.values())
