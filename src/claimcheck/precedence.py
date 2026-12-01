"""Learn which denial code a payer reports when a claim breaks several rules.

Method (simple counting): for every pair of rules that failed together on a past denied claim,
count which of the two the payer reported; a rule "beats" another if it was reported more
often. A pair the payer has never shown falls back to the evidence from all payers. Then each
rule is placed above every rule it beat. Where the evidence goes round in a circle (A beats B,
B beats C, C beats A), the rule with the best wins-minus-losses goes first; with no evidence at
all, the default order (D01..D10) decides.

(A first version ranked purely by wins minus losses. It put D09 above D10 for Summit although
D10 beat D09 in all 12 head-to-head cases: a sparse overall score overrode direct evidence.)

The learned order is not used directly in production: it goes into `config/rules.yaml`, where
a person reviews it like any other rule change. The evaluation re-learns it walk-forward.
"""

from collections import Counter
from collections.abc import Iterable
from itertools import combinations

from claimcheck.engine import Verdict
from claimcheck.rules import DENIAL_CODES, DenialCode

Pair = tuple[str, str]  # (winner, loser)


def pairwise_wins(verdicts: Iterable[Verdict]) -> dict[str, Counter[Pair]]:
    """Per payer (every payer in the history, with or without evidence): how often the
    reported code beat each other failed code."""
    wins: dict[str, Counter[Pair]] = {}
    for v in verdicts:
        if v.claim.source != "history":
            continue
        counter = wins.setdefault(v.claim.payer, Counter())
        reported = v.claim.actual_code
        failed = {f.code for f in v.failures}
        if reported not in failed or len(failed) < 2:
            continue
        for other in failed - {reported}:
            counter[(reported, other)] += 1
    return wins


def _winner(a: str, b: str, wins: Counter[Pair]) -> str | None:
    if wins[(a, b)] > wins[(b, a)]:
        return a
    if wins[(b, a)] > wins[(a, b)]:
        return b
    return None


def rank(payer_wins: Counter[Pair], all_wins: Counter[Pair]) -> list[DenialCode]:
    beats: set[Pair] = set()
    for a, b in combinations(DENIAL_CODES, 2):
        own_evidence = payer_wins[(a, b)] + payer_wins[(b, a)] > 0
        winner = _winner(a, b, payer_wins if own_evidence else all_wins)
        if winner is not None:
            beats.add((winner, b if winner == a else a))

    order: list[DenialCode] = []
    remaining = list(DENIAL_CODES)
    while remaining:
        # Rules no remaining rule beats may go next.
        free = [c for c in remaining if not any((o, c) in beats for o in remaining)]
        if not free:  # a cycle: take the rule with the best record among those left
            free = remaining

        def net_wins(code: DenialCode) -> int:
            return sum(((code, o) in beats) - ((o, code) in beats) for o in remaining)

        best = min(free, key=lambda c: (-net_wins(c), DENIAL_CODES.index(c)))
        order.append(best)
        remaining.remove(best)
    return order


def learn_priority(verdicts: Iterable[Verdict]) -> dict[str, list[DenialCode]]:
    wins = pairwise_wins(verdicts)
    pooled: Counter[Pair] = sum(wins.values(), Counter())
    return {payer: rank(payer_wins, pooled) for payer, payer_wins in sorted(wins.items())}
