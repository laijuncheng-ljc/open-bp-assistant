"""Solve the opponent's draft for a specified five-hero formation."""

from __future__ import annotations

from itertools import combinations
from math import inf, isclose

from .rules import BP_RULES
from .state import BPAction, SLOT_STRIDE, available_slot_ids

MAX_STATES = 150_000


class _Limit(Exception):
    pass


def response(follow, side, evaluator, projection, excluded=()):
    """Keep the current action and the target five. Re-solve opponent picks and our bans."""
    original, (ours, prior), path = projection
    enemy = 1 - side
    rules = [r for r in BP_RULES[follow.sequence - 1 :] if r.target_side == enemy]
    box = evaluator.box[enemy]
    chosen = follow.picked_1 if enemy else follow.picked_0
    locked = tuple(a for a in box if chosen & (1 << (a % SLOT_STRIDE)))
    available = available_slot_ids(follow, enemy, box)

    strength = dict.fromkeys(available, 0.0)
    values = {}
    for members in combinations(available, 5 - len(locked)):
        team = tuple(sorted(locked + members))
        score = evaluator.compare(ours, team)
        for a in members:
            strength[a] += score
        if team not in excluded:
            values[members] = score
    rank = sorted(available, key=strength.get)
    n = len(rank)
    bits = tuple(1 << i for i in range(n))
    slot = dict(zip(rank, bits))
    terminal = {sum(slot[a] for a in ids): value for ids, value in values.items()}
    values.clear()
    if not terminal:
        return None
    stats = dict(
        own=ours,
        locked=locked,
        available=n,
        lineups=len(terminal),
        excluded=len(excluded),
        exact=True,
        prior=prior,
        prior_value=original,
    )
    memo, menus = {}, {}
    counts = [0] * len(rules)

    def solve(picked, left, depth, alpha, beta):
        if depth == len(rules):
            return terminal.get(picked), ()
        key = left << n | picked
        if key in memo:
            value, moves, bound = memo[key]
            if bound == 0 or (bound > 0 and value >= beta) or (bound < 0 and value <= alpha):
                return value, moves
        if len(memo) >= MAX_STATES:
            raise _Limit
        counts[depth] += 1
        rule = rules[depth]
        ban = rule.action_type == "Ban"
        many = rule.target_count == 2
        index = left << 1 | many
        if index not in menus:
            slots = [bit for bit in bits if left & bit]
            menus[index] = [a | b for a, b in combinations(slots, 2)] if many else slots
        start_a, start_b = alpha, beta
        best, principal = None, ()
        for move in menus[index]:
            value, tail = solve(picked if ban else picked | move, left ^ move, depth + 1, alpha, beta)
            if value is None:
                continue
            if best is None or (value > best if ban else value < best):
                best, principal = value, (move,) + tail
                if ban:
                    alpha = max(alpha, value)
                else:
                    beta = min(beta, value)
                if alpha >= beta:
                    break
        bound = 0
        if best is not None:
            bound = -1 if best <= start_a else 1 if best >= start_b else 0
        memo[key] = best, principal, bound
        return best, principal

    try:
        value, moves = solve(0, (1 << n) - 1, 0, -inf, inf)
    except _Limit:
        stats.update(exact=False, reason="state_limit", nodes=sum(counts), by_depth=counts, enemy=prior, value=original)
        return projection, stats
    finally:
        memo.clear()
        menus.clear()
        terminal.clear()

    replacements = {}
    team = list(locked)
    for rule, move in zip(rules, moves, strict=True):
        ids = tuple(sorted(a for i, a in enumerate(rank) if bits[i] & move))
        if rule.action_type == "Pick":
            team.extend(ids)
        replacements[rule.sequence] = BPAction(
            rule.sequence,
            rule.active_side,
            enemy,
            rule.action_type,
            sum(1 << (a % SLOT_STRIDE) for a in ids),
            ids,
        )
    theirs = tuple(sorted(team))
    if not isclose(value, evaluator.compare(ours, theirs), abs_tol=1e-10):
        raise ValueError("Opponent response value does not match terminal comparison.")
    witness = tuple(replacements.get(a.sequence, a) for a in path)
    stats.update(nodes=sum(counts), by_depth=counts, enemy=theirs, value=value)
    return (value, (ours, theirs), witness), stats
