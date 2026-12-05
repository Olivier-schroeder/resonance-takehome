"""The demo app runs and shows the right numbers (Streamlit's own test harness, no browser)."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).parents[1] / "src" / "claimcheck" / "app.py")


@pytest.fixture(scope="module")
def app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    return at


def test_app_runs_without_errors(app: AppTest) -> None:
    assert not app.exception
    assert [t.label for t in app.tabs] == [
        "Claims to check",
        "Rule updates",
        "How well it works",
        "Data quality",
        "Open shifts",
    ]


def test_headline_numbers_match_the_engine(app: AppTest) -> None:
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Claims"] == "546"
    assert metrics["Predicted denied"] == "169"
    assert metrics["For human review"] == "31"


def test_a_denied_claim_shows_its_reason_fix_and_source(app: AppTest) -> None:
    assert any("Expected to be **denied" in e.value for e in app.error)
    text = " ".join(m.value for m in app.markdown)
    assert "**Fix:**" in text


def test_the_harbor_demo_proposal_is_ready_for_approval(app: AppTest) -> None:
    text = " ".join(m.value for m in app.markdown)
    assert "Rule proposal: PY02" in text
    assert "**Status:** needs approval" in text


def test_open_shifts_headline_numbers(app: AppTest) -> None:
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Open shifts"] == "45"
    assert metrics["With candidates"] == "35"
    assert metrics["Need a coordinator"] == "10"


def test_open_shifts_show_a_ranking_and_no_rule_disagreement(app: AppTest) -> None:
    assert any("Offer in this order" in s.value for s in app.success)
    assert not any("disagree" in w.value for w in app.warning)
