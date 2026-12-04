"""Settings for open-shift matching, read from `config/shift_scoring.yaml` (strict schema)."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "shift_scoring.yaml"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Policy(Strict):
    max_distance_km: float
    travel_speed_kmh: float
    travel_buffer_minutes: float
    skills_for_care_need: dict[str, list[str]]


class Weights(Strict):
    continuity: float
    acceptance: float
    no_shows: float
    responsiveness: float
    distance: float
    gender_preference: float
    hours_headroom: float


class Scoring(Strict):
    weights: Weights
    continuity_full_visits: int
    acceptance_prior_strength: float
    max_no_show_rate: float
    response_cap_min_minutes: float
    response_cap_max_minutes: float


class Settings(Strict):
    policy: Policy
    scoring: Scoring


def load_settings(path: Path = CONFIG_PATH) -> Settings:
    return Settings.model_validate(yaml.safe_load(path.read_text()))
