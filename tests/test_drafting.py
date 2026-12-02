"""The LLM call, without the LLM: a stub client stands in for the API (no cost, no key)."""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from claimcheck.drafting import MODEL, DraftingError, RuleProposal, draft
from claimcheck.drafting_eval import cases, run_case
from claimcheck.rules import load_rules

RULES = load_rules()
HARBOR = RULES.payers["PY02"]


class StubMessages:
    def __init__(self, stop_reason: str, proposal: RuleProposal | None) -> None:
        self.stop_reason, self.proposal = stop_reason, proposal
        self.calls: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            parsed_output=self.proposal,
            model=MODEL,
            usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
        )


class StubClient:
    def __init__(self, stop_reason: str = "end_turn", proposal: RuleProposal | None = None):
        self.messages = StubMessages(stop_reason, proposal)
        self.beta = SimpleNamespace(messages=self.messages)


NO_CHANGE = RuleProposal(proposed_rules=HARBOR, changes=[], quotes=[], open_questions=[])


def test_the_request_asks_for_the_schema_and_enables_the_refusal_fallback(tmp_path: Path) -> None:
    client = StubClient(proposal=NO_CHANGE)
    draft("notice.md", "No change.", HARBOR, cache_dir=tmp_path, client=client)
    [call] = client.messages.calls
    assert call["model"] == MODEL
    assert call["output_format"] is RuleProposal
    assert call["fallbacks"] == "default"
    assert "notice.md" in call["messages"][0]["content"]


def test_the_second_identical_request_is_answered_from_the_cache(tmp_path: Path) -> None:
    client = StubClient(proposal=NO_CHANGE)
    first = draft("notice.md", "No change.", HARBOR, cache_dir=tmp_path, client=client)
    second = draft("notice.md", "No change.", HARBOR, cache_dir=tmp_path, client=client)
    assert len(client.messages.calls) == 1
    assert (first.from_cache, second.from_cache) == (False, True)
    assert second.proposal == first.proposal


def test_a_different_document_or_rule_set_is_a_new_question(tmp_path: Path) -> None:
    client = StubClient(proposal=NO_CHANGE)
    draft("notice.md", "No change.", HARBOR, cache_dir=tmp_path, client=client)
    draft("notice.md", "Another text.", HARBOR, cache_dir=tmp_path, client=client)
    draft("notice.md", "No change.", RULES.payers["PY01"], cache_dir=tmp_path, client=client)
    assert len(client.messages.calls) == 3


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_no_usable_answer_fails_closed(tmp_path: Path, stop_reason: str) -> None:
    client = StubClient(stop_reason=stop_reason, proposal=None)
    with pytest.raises(DraftingError):
        draft("notice.md", "Text.", HARBOR, cache_dir=tmp_path, client=client)
    assert list(tmp_path.iterdir()) == []  # nothing saved, nothing changes


def test_the_four_evaluation_cases_start_from_the_right_rules() -> None:
    names = [(c.payer_id, c.base == c.expected) for c in cases(RULES)]
    assert names == [("PY01", False), ("PY02", False), ("PY03", False), ("PY01", True)]


@pytest.mark.live
@pytest.mark.skipif(
    os.environ.get("CLAIMCHECK_LIVE") != "1",
    reason="calls the real API: set CLAIMCHECK_LIVE=1 and ANTHROPIC_API_KEY",
)
def test_live_the_llm_drafts_every_case_right() -> None:
    results = [
        run_case(c, refresh=True, cache_dir=Path("proposals/llm_cache")) for c in cases(RULES)
    ]
    assert [r.differences for r in results] == [[], [], [], []]
    assert all(r.checks_passed for r in results)
