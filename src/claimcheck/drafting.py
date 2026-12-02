"""The only place an LLM is used: draft a change to one payer's rules from a payer document.

The LLM reads a bulletin (or contract amendment) and the payer's current rules, and returns
the rules as they should be afterwards, in the same schema the engine uses, with the exact
sentences that support each change and any open questions. It proposes; it never decides.
`review.py` checks the proposal with plain code and a person approves it.

Every answer is stored in `proposals/llm_cache/`, keyed by everything that shaped it (model,
prompt version, document, current rules), so the demo and the tests replay it offline and
nothing is paid for twice.
"""

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import anthropic
from pydantic import BaseModel, ConfigDict

from claimcheck.rules import RULES_PATH, PayerRules

MODEL = "claude-opus-5-5"  # few calls, correctness matters, cost is cents
PROMPT_VERSION = "2026-12-02.1"  # bump when the prompt changes: invalidates the cache
PROPOSALS_DIR = RULES_PATH.parents[1] / "proposals"
CACHE_DIR = PROPOSALS_DIR / "llm_cache"

SYSTEM_PROMPT = """\
You maintain the billing rules of a pre-submission claim checker for US home care agencies.
You receive one payer document (a provider bulletin, notice or contract amendment) and that
payer's current rules. Return the payer's complete rules as they must be after the document
takes effect.

How the rules work:
- Units are 15 minutes. `rounding` converts verified visit minutes to billable units.
- `timely_filing` periods apply by date of service: a claim must be received within `days`
  days of the date of service, using the period with the latest `effective_from` on or before
  the date of service. An empty list means no filing limit.
- `modifiers`: for a service code and date of service, the one rule that applies says which
  modifier is required. `days` is all, weekdays (Mon-Fri) or weekends (Sat-Sun);
  `effective_from` / `effective_until` bound it by date of service (inclusive).
- `billing_increment`: units must be a multiple of `units` from `effective_from` (date of
  service) on; `documented` is true when a payer document states the rule.
- `priority` is learned from claims history and is not yours to change.

Rules for your answer:
1. Change only what the document requires. Copy every other setting exactly, including its
   `source`.
2. When the document replaces an existing rule from a date on, end or narrow the old rule so
   that exactly one rule applies to any service and date. Never leave two rules that both
   apply.
3. For every new or changed setting, set `source` to the document's name and, if it has one,
   its section or subject.
4. In `quotes`, copy the exact sentences from the document that support each change, word for
   word.
5. In `changes`, describe each change in one plain-English sentence a billing specialist
   understands.
6. In `open_questions`, list anything the document leaves unclear. Do not guess silently.
7. If the document changes no billing rule, return the current rules unchanged with empty
   `changes` and `quotes`.
"""


class RuleProposal(BaseModel):
    """What the LLM must return (enforced by structured outputs and validated by pydantic)."""

    model_config = ConfigDict(extra="forbid")

    proposed_rules: PayerRules
    changes: list[str]
    quotes: list[str]
    open_questions: list[str]


@dataclass(frozen=True)
class Draft:
    proposal: RuleProposal
    cache_key: str
    model: str  # the model that answered (a refusal fallback could change it)
    from_cache: bool
    input_tokens: int
    output_tokens: int


class DraftingError(RuntimeError):
    """The LLM gave no usable proposal. Nothing changes (fail closed)."""


class MessagesClient(Protocol):
    """The slice of `anthropic.Anthropic` we use (lets tests pass a stub, never the API)."""

    @property
    def beta(self) -> Any: ...


def user_message(document_name: str, document_text: str, current: PayerRules) -> str:
    return (
        f"<document name={json.dumps(document_name)}>\n{document_text}\n</document>\n\n"
        f"<current_rules>\n{current.model_dump_json(indent=2)}\n</current_rules>"
    )


def cache_key(document_name: str, document_text: str, current: PayerRules) -> str:
    parts = [MODEL, PROMPT_VERSION, SYSTEM_PROMPT, document_name, document_text]
    parts.append(current.model_dump_json())
    return hashlib.sha256("\n\0\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _call_llm(client: MessagesClient, message: str) -> tuple[RuleProposal, str, int, int]:
    response = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        # On a policy decline the API re-runs the request on a fallback model (opt-in).
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium"},
        output_format=RuleProposal,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": message}],
    )
    if response.stop_reason == "refusal":
        raise DraftingError("The model declined to draft a proposal; no rules were changed.")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise DraftingError(f"No usable proposal (stop reason: {response.stop_reason}).")
    usage = response.usage
    return response.parsed_output, response.model, usage.input_tokens, usage.output_tokens


def draft(
    document_name: str,
    document_text: str,
    current: PayerRules,
    *,
    refresh: bool = False,
    cache_dir: Path = CACHE_DIR,
    client: MessagesClient | None = None,
) -> Draft:
    """Return the LLM's proposal, from the cache when this exact question was asked before."""
    key = cache_key(document_name, document_text, current)
    path = cache_dir / f"{key}.json"
    if path.exists() and not refresh:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return Draft(
            proposal=RuleProposal.model_validate(saved["proposal"]),
            cache_key=key,
            model=saved["model"],
            from_cache=True,
            input_tokens=saved["input_tokens"],
            output_tokens=saved["output_tokens"],
        )

    message = user_message(document_name, document_text, current)
    proposal, model, tokens_in, tokens_out = _call_llm(client or anthropic.Anthropic(), message)
    cache_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "cache_key": key,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "document_name": document_name,
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "proposal": proposal.model_dump(mode="json"),
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    return Draft(proposal, key, model, False, tokens_in, tokens_out)
