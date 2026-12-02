"""Plain-code review of a proposal, the impact replay, and the human approval step."""

import datetime as dt
import shutil
from pathlib import Path
from typing import Literal

import polars as pl
import pytest

from claimcheck import review
from claimcheck.clean import clean
from claimcheck.drafting import Draft, RuleProposal
from claimcheck.drafting_eval import behaviour, differences
from claimcheck.ingest import load_raw
from claimcheck.prepare import claim_stream
from claimcheck.rules import RULES_PATH, DailyMax, ModifierRule, PayerRules, load_rules

RULES = load_rules()
HARBOR = RULES.payers["PY02"]
BULLETIN = (RULES_PATH.parents[1] / "data/raw/payers/PY02_harbor_bulletin_2026-08.md").read_text(
    encoding="utf-8"
)
ALWAYS_U2 = ModifierRule(service_code="T1019", modifier="U2", days="all", source="guide")
BEFORE_BULLETIN = HARBOR.model_copy(update={"modifiers": [ALWAYS_U2]})


def _draft(proposed: PayerRules, quotes: list[str], changes: list[str] | None = None) -> Draft:
    proposal = RuleProposal(
        proposed_rules=proposed,
        changes=["a change"] if changes is None else changes,
        quotes=quotes,
        open_questions=[],
    )
    return Draft(proposal, "key", "claude-opus-5-5", True, 1000, 200)


def test_quotes_must_appear_in_the_document() -> None:
    # The bulletin writes **U3** in bold; a plain quote still matches.
    real = _draft(HARBOR, ["must be billed with modifier U3 instead of U2"])
    invented = _draft(HARBOR, ["U3 is required on public holidays"])
    assert review.check_quotes(real, BULLETIN).passed
    assert not review.check_quotes(invented, BULLETIN).passed
    assert not review.check_quotes(_draft(HARBOR, []), BULLETIN).passed  # change, no evidence


def test_the_learned_priority_order_is_locked() -> None:
    reordered = HARBOR.priority.model_copy(update={"order": list(reversed(HARBOR.priority.order))})
    changed = HARBOR.model_copy(update={"priority": reordered})
    assert not review.check_scope(HARBOR, changed).passed
    assert review.check_scope(BEFORE_BULLETIN, HARBOR).passed


def test_a_naive_append_that_leaves_two_rules_on_weekends_is_rejected() -> None:
    u3 = ModifierRule(
        service_code="T1019",
        modifier="U3",
        days="weekends",
        effective_from=dt.date(2026, 9, 1),
        source="notice",
    )
    naive = HARBOR.model_copy(update={"modifiers": [ALWAYS_U2, u3]})
    check = review.check_overlap(naive)
    assert not check.passed
    assert "T1019" in check.detail
    assert review.check_overlap(HARBOR).passed


def test_diff_shows_the_old_rule_narrowed_and_the_new_ones_added() -> None:
    lines = review.diff(BEFORE_BULLETIN, HARBOR)
    assert sum(line.startswith("- modifiers") for line in lines) == 1
    assert sum(line.startswith("+ modifiers") for line in lines) == 3
    assert any("modifier=U3" in line and "days=weekends" in line for line in lines)


def test_behaviour_ignores_how_the_rules_are_written() -> None:
    """Same requirements, different wording: counts as the same answer."""

    def rule(
        modifier: str, days: Literal["all", "weekdays", "weekends"], **dates: dt.date
    ) -> ModifierRule:
        return ModifierRule(service_code="T1019", modifier=modifier, days=days, source="x", **dates)

    rewritten = HARBOR.model_copy(
        update={
            "modifiers": [
                rule("U2", "weekdays"),
                rule("U2", "weekends", effective_until=dt.date(2026, 8, 31)),
                rule("U3", "weekends", effective_from=dt.date(2026, 9, 1)),
            ]
        }
    )
    assert differences(HARBOR, rewritten) == []
    assert differences(HARBOR, BEFORE_BULLETIN) != []
    assert behaviour(HARBOR)["daily_unit_max"] == 32


def test_impact_of_the_harbor_bulletin_on_real_claims() -> None:
    """Without the bulletin, 26 correctly billed weekend U3 claims would be wrongly denied."""
    stream = claim_stream(clean(load_raw()))
    before = RULES.model_copy(update={"payers": {**RULES.payers, "PY02": BEFORE_BULLETIN}})
    i = review.impact(stream, before, "PY02", HARBOR)
    assert (i.history_changed, i.history_now_right, i.history_was_right) == (36, 33, 0)
    assert i.to_check_changed == 14
    assert i.accuracy_after[1] > i.accuracy_before[1]
    assert isinstance(i.examples, pl.DataFrame)


# --- Approval -------------------------------------------------------------------------------


@pytest.fixture
def rules_file(tmp_path: Path) -> Path:
    path = tmp_path / "rules.yaml"
    shutil.copy(RULES_PATH, path)
    return path


def _saved_proposal(tmp_path: Path, proposed: PayerRules, quotes: list[str]) -> Path:
    r = review.review(
        "PY02", "notice.md", "The daily maximum is now 30 units.", _draft(proposed, quotes), HARBOR
    )
    _, data = review.save(r, tmp_path / "proposals")
    return data


def test_approval_changes_only_the_approved_setting(tmp_path: Path, rules_file: Path) -> None:
    proposed = HARBOR.model_copy(update={"daily_unit_max": DailyMax(units=30, source="notice")})
    proposal = _saved_proposal(tmp_path, proposed, ["The daily maximum is now 30 units."])
    before_text = rules_file.read_text(encoding="utf-8")

    fields, _ = review.approve(proposal, "Olivier", rules_file)

    assert fields == ["daily_unit_max"]
    after = load_rules(rules_file)
    assert after.payers["PY02"].daily_unit_max == DailyMax(units=30, source="notice")
    assert after.payers["PY01"] == RULES.payers["PY01"]  # other payers untouched
    after_text = rules_file.read_text(encoding="utf-8")
    assert "# Change process" in after_text  # comments kept
    changed_lines = set(after_text.splitlines()) ^ set(before_text.splitlines())
    assert len(changed_lines) <= 4  # just the daily maximum block


def test_approval_records_who_and_cannot_be_repeated(tmp_path: Path, rules_file: Path) -> None:
    proposed = HARBOR.model_copy(update={"daily_unit_max": DailyMax(units=30, source="notice")})
    proposal = _saved_proposal(tmp_path, proposed, ["The daily maximum is now 30 units."])
    review.approve(proposal, "Olivier", rules_file)
    assert "approved_by: Olivier" in proposal.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="already"):
        review.approve(proposal, "Olivier", rules_file)


def test_a_proposal_that_failed_its_checks_cannot_be_approved(
    tmp_path: Path, rules_file: Path
) -> None:
    proposed = HARBOR.model_copy(update={"daily_unit_max": DailyMax(units=30, source="notice")})
    proposal = _saved_proposal(tmp_path, proposed, ["An invented sentence."])
    with pytest.raises(ValueError, match="failed its checks"):
        review.approve(proposal, "Olivier", rules_file)


def test_a_stale_proposal_cannot_be_approved(tmp_path: Path, rules_file: Path) -> None:
    proposed = HARBOR.model_copy(update={"daily_unit_max": DailyMax(units=30, source="notice")})
    proposal = _saved_proposal(tmp_path, proposed, ["The daily maximum is now 30 units."])
    text = rules_file.read_text(encoding="utf-8")
    rules_file.write_text(
        text.replace("units: 32", "units: 31"), encoding="utf-8"
    )  # rules moved on
    with pytest.raises(ValueError, match="changed since"):
        review.approve(proposal, "Olivier", rules_file)
