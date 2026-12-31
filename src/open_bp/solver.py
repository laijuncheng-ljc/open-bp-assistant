"""Standalone personalized Peak Arena BP solver."""

from __future__ import annotations

import math
from functools import lru_cache
from itertools import combinations
from math import isclose, isfinite
from typing import Any

from .evaluator import TIER_PICK_DELTA, PersonalizedEvaluator, mask_of, slots
from .formation_response import response
from .knowledge import KnowledgePack
from .profile import UserProfile
from .rules import BP_RULES, rule_for_sequence
from .skeleton import analyze_skeletons
from .state import BPState, SLOT_STRIDE, apply_action, available_slot_ids, legal_actions, validate_action_history


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _prepare(state: dict[str, Any]) -> tuple[BPState, dict[int, list[dict[str, int]]], list[dict[str, Any]]]:
    if not isinstance(state, dict) or not _positive(state.get("map")):
        raise ValueError("请选择地图")
    if type(state.get("side")) is not int or state["side"] not in (0, 1):
        raise ValueError("请选择我方先后手")
    boxes, steps = state.get("boxes"), state.get("steps")
    if not isinstance(boxes, (list, tuple)) or len(boxes) != 2:
        raise ValueError("需要两套盒子")
    if not isinstance(steps, (list, tuple)) or len(steps) > len(BP_RULES):
        raise ValueError("禁选记录无效")
    rosters: dict[int, list[dict[str, int]]] = {}
    lookup: list[dict[int, int]] = []
    for side, box in enumerate(boxes):
        if (
            not isinstance(box, (list, tuple))
            or len(box) != 15
            or not all(map(_positive, box))
            or len(set(box)) != 15
        ):
            raise ValueError("每方必须有 15 个不同的英雄")
        lookup.append({hero: side * SLOT_STRIDE + slot for slot, hero in enumerate(box)})
        rosters[side] = [dict(slot_id=slot_id, hero_id=hero) for hero, slot_id in lookup[side].items()]
    history: list[dict[str, Any]] = []
    for rule, heroes in zip(BP_RULES, steps):
        slots_map = lookup[rule.target_side]
        if (
            not isinstance(heroes, (list, tuple))
            or len(heroes) > rule.target_count
            or not all(_positive(h) and h in slots_map for h in heroes)
        ):
            raise ValueError(f"第 {rule.sequence} 步的目标无效")
        history.append(
            dict(
                sequence=rule.sequence,
                side=rule.active_side,
                action=rule.action_type,
                slot_ids=[slots_map[h] for h in heroes],
            )
        )
    checked = validate_action_history(history, rosters)
    if not checked.valid:
        raise ValueError(f"第 {checked.valid_prefix_length + 1} 步人数不符或英雄已被选禁")
    return checked.state, rosters, history


def validate(state: dict[str, Any]) -> None:
    _prepare(state)


def _teams(node: BPState, side: int) -> tuple[tuple[int, ...], tuple[int, ...]]:
    return tuple(tuple(slots(mask_of(node, s), s)) for s in (side, 1 - side))


def _widths(root: BPState) -> list[int]:
    left = [15 - (mask_of(root, s) | mask_of(root, s, False)).bit_count() for s in (0, 1)]
    sizes = []
    for rule in BP_RULES[root.sequence - 1 :]:
        sizes.append(math.comb(left[rule.target_side], rule.target_count))
        left[rule.target_side] -= rule.target_count
    budget = 11520
    if math.prod(sizes) <= budget:
        return sizes
    root_rule = BP_RULES[root.sequence - 1]
    root_w = sizes[0]
    if root_rule.action_type == "Ban" and root.sequence < 11:
        # Focus early/mid-game ban search on top threat/combo-disrupting bans so freed budget widens
        # opponent replies and prevents low-threat garbage bans from gaming narrow 1-width subtrees.
        root_cap = 15 if root_rule.target_count == 2 else 10
        root_w = min(root_w, root_cap)
    widths = [root_w] + [1] * (len(sizes) - 1)
    for i in (1, 2):
        if i < len(sizes):
            widths[i] = min(3, sizes[i])
    for i in range(len(sizes) - 1, max(0, len(sizes) - 4), -1):
        widths[i] = max(widths[i], min(sizes[i], budget // (math.prod(widths) // widths[i])))
    if len(sizes) > 5 and widths[-3] < sizes[-3] and sizes[-3] == 6:
        widths[1:3] = [2, 2]
        widths[-3] = min(sizes[-3], budget // (math.prod(widths) // widths[-3]))
    for i in range(3, len(sizes) - 3):
        if math.prod(widths) * 2 > budget:
            break
        widths[i] = min(2, sizes[i])
    return widths


def _delay_risk(root: BPState, ev: PersonalizedEvaluator, pick, delayed: int) -> dict[str, Any]:
    following = apply_action(root, pick)
    rule = rule_for_sequence(following.sequence)
    if rule.action_type != "Ban" or rule.target_count != 2 or rule.target_side != pick.target_side:
        raise ValueError("First-pick follow-up ban sequence mismatch.")
    logits = ev.logits(following)
    pairs = [(a, b, logits[a] + logits[b]) for a, b in combinations(sorted(logits), 2)]
    peak = max(score for _, _, score in pairs)
    total = math.fsum(math.exp(score - peak) for _, _, score in pairs)
    denied = math.fsum(math.exp(score - peak) for a, b, score in pairs if delayed in (a, b))
    rank = 1 + sum(score > logits[delayed] for score in logits.values())
    return dict(
        first=pick.slot_ids[0],
        delayed=delayed,
        pairs=len(pairs),
        risk=denied / total,
        rank=rank,
        projected_ban=rank <= rule.target_count,
    )


def _opening_pick(root: BPState, side: int, ev: PersonalizedEvaluator, proposals: dict[int, Any], joint):
    actor = rule_for_sequence(root.sequence).active_side
    logits = ev.logits(root)
    if actor == side:
        # Respect user's 4 preference tags (偏好 / 正常 / 低练度 / 绝不用(Ban)) on own first pick too,
        # while keeping opponent turns 100% blind to private user tags.
        policy = max(
            proposals,
            key=lambda a: logits[a] + TIER_PICK_DELTA.get(ev.hero_tier[a], 0.0) + ev.variant_single_delta.get(a, 0.0),
        )
    else:
        policy = max(proposals, key=lambda a: logits[a])
    contender = joint[2][0].slot_ids[0]
    sign = 1 if actor == side else -1
    info: dict[str, Any] = dict(
        policy=policy,
        contender=contender,
        picked=contender,
        tests=[],
        values=[dict(actor=a, logit=logits[a], joint=sign * row[0]) for a, row in proposals.items()],
    )
    if policy == contender:
        info["reason"] = "agreement"
        return joint, info
    if not ev.has_policy_support(policy):
        info["reason"] = "no_policy_support"
        return joint, info

    local = int(actor != side)
    trials = (policy, contender)
    wait_for_contender = _delay_risk(root, ev, proposals[policy][2][0], contender)
    wait_for_policy = _delay_risk(root, ev, proposals[contender][2][0], policy)
    info["delay"] = [wait_for_contender, wait_for_policy]
    tested = set()
    for reference in trials:
        _, teams, opposing_path = proposals[reference]
        theirs = teams[1 - local]
        if theirs in tested:
            continue
        tested.add(theirs)
        values = []
        for pick in trials:
            _, pair, path = proposals[pick]
            ours = pair[local]
            witness = tuple(a if a.target_side == actor else b for a, b in zip(path, opposing_path, strict=True))
            follow = apply_action(root, witness[0])
            projection = (ev.compare(theirs, ours), (theirs, ours), witness)
            result, audit = response(follow, 1 - actor, ev, projection)
            values.append(
                dict(
                    pick=pick,
                    value=-result[0],
                    exact=audit["exact"],
                    nodes=audit["nodes"],
                    domain=audit["lineups"],
                    first_ban=result[2][1].slot_ids,
                    team=result[1][1],
                )
            )
        info["tests"].append(dict(opponent=theirs, alternatives=values, delta=values[1]["value"] - values[0]["value"]))

    complete = all(x["exact"] for test in info["tests"] for x in test["alternatives"])
    deltas = [test["delta"] for test in info["tests"]]
    can_wait = not wait_for_contender["projected_ban"] and wait_for_contender["risk"] < wait_for_policy["risk"]
    if not complete:
        reason = "incomplete_challenge"
    elif min(deltas) < -1e-10 or max(deltas) <= 1e-10:
        reason = "unstable_challenge"
    elif can_wait:
        reason = "lower_delay_risk"
    else:
        info["reason"] = "confirmed_challenge"
        return joint, info
    info.update(picked=policy, reason=reason)
    return proposals[policy], info


def _three(ordered):
    selected, duplicates, seen = [], [], set()
    for row in ordered:
        if row[1] in seen:
            duplicates.append(row)
            continue
        selected.append(row)
        seen.add(row[1])
        if len(selected) == 3:
            break
    return (selected + duplicates)[:3]


def _opening(root: BPState, rosters, side: int, ev: PersonalizedEvaluator):
    widths = _widths(root)
    menus = {}

    def options(node):
        target = BP_RULES[node.sequence - 1].target_side
        key = node.sequence, mask_of(node, target) | mask_of(node, target, False)
        if key not in menus:
            menus[key] = legal_actions(node, rosters)
        moves = menus[key]
        width = widths[node.sequence - root.sequence]
        return ev.order(node, moves)[:width] if len(moves) > width else moves

    def project(node, move):
        value, pair, tail = visit(apply_action(node, move))
        return value, pair, (move,) + tail

    @lru_cache(None)
    def visit(node):
        if node.complete:
            pair = _teams(node, side)
            return ev.compare(*pair), pair, ()
        best = max if BP_RULES[node.sequence - 1].active_side == side else min
        return best((project(node, move) for move in options(node)), key=lambda row: row[0])

    branches = [project(root, move) for move in options(root)]
    visit.cache_clear()
    menus.clear()
    rule = BP_RULES[root.sequence - 1]
    ranked = sorted(branches, key=lambda row: row[0], reverse=rule.active_side == side)
    is_first_pick = rule.action_type == "Pick" and not mask_of(root, rule.active_side)
    if is_first_pick:
        candidates = {row[2][0].slot_ids[0]: row for row in branches}
        first, audit = _opening_pick(root, side, ev, candidates, ranked[0])
        tested = {audit["policy"], audit["contender"]}
        ranked = [first] + [row for row in ranked if row[2][0].slot_ids[0] not in tested]
        out = []
        for projection in _three(ranked):
            child = apply_action(root, projection[2][0])
            branch, _audit = response(child, side, ev, projection)
            out.append(branch)
        return out

    # For ban and non-opening pick steps, verify top candidates with symmetric exact best-response:
    # 1) re-solve opponent picks against our projected 5;
    # 2) re-solve opponent bans against OUR box so hallucinated own-5 lines cannot survive;
    # 3) confirm enemy response against our verified surviving own-5, then re-sort strictly by exact score.
    verify_k = 3 if root.sequence <= 2 else 5
    top_candidates = []
    seen_moves = set()
    for row in ranked:
        mk = row[2][0].slot_ids
        if mk in seen_moves:
            continue
        seen_moves.add(mk)
        top_candidates.append(row)
        if len(top_candidates) >= verify_k:
            break

    verified = []
    for projection in top_candidates:
        child = apply_action(root, projection[2][0])
        b1, _a1 = response(child, side, ev, projection)
        ours1, theirs1 = b1[1]
        def_proj = (ev.compare(theirs1, ours1), (theirs1, ours1), b1[2])
        b_def, a_def = response(child, 1 - side, ev, def_proj)
        if a_def.get("exact") and b_def[1][1] != ours1:
            ours2 = b_def[1][1]
            conf_proj = (-b_def[0], (ours2, theirs1), b_def[2])
            b2, _a2 = response(child, side, ev, conf_proj)
            verified.append(b2)
        else:
            verified.append(b1)

    verified.sort(key=lambda row: row[0], reverse=rule.active_side == side)
    return _three(verified)


def _links(states, count: int, pick: int):
    index, edges = {}, []
    for chosen, left in states:
        links = []
        for move in combinations(left, count):
            taken = tuple(sorted(chosen + move)) if pick else chosen
            future = taken, tuple(i for i in left if i not in move)
            links.append((move, index.setdefault(future, len(index))))
        edges.append(links)
    return list(index), edges


def _ending(root: BPState, rosters, side: int, ev: PersonalizedEvaluator):
    rules = BP_RULES[root.sequence - 1 :]
    actor = rules[0].active_side
    boxes = [
        [(tuple(slots(mask_of(root, s), s)), available_slot_ids(root, s, ev.box[s]))]
        for s in (0, 1)
    ]
    layers = []
    for rule in rules:
        s = rule.target_side
        boxes[s], edges = _links(boxes[s], rule.target_count, rule.action_code)
        layers.append((rule, edges))
    teams = [[chosen for chosen, _ in box] for box in boxes]
    values = tuple(
        tuple(ev.compare(a, b) if actor == 0 else ev.compare(b, a) for b in teams[1])
        for a in teams[0]
    )
    child = {}
    for rule, edges in reversed(layers):
        rows = tuple(zip(*values)) if rule.target_side else values
        child[rule.sequence] = rows
        best = max if rule.active_side == actor else min
        backed = tuple(tuple(map(best, zip(*(rows[j] for _, j in links)))) for links in edges)
        values = tuple(zip(*backed)) if rule.target_side else backed
    results = []
    for first in layers[0][1][0]:
        node, ids, path = root, [0, 0], []
        for rule, edges in layers:
            target = rule.target_side
            matrix, column = child[rule.sequence], ids[1 - target]
            best = max if rule.active_side == actor else min
            move, row = first if not path else best(edges[ids[target]], key=lambda x: matrix[x[1]][column])
            if not path:
                score = matrix[row][column]
            ids[target] = row
            action = next(a for a in legal_actions(node, rosters) if a.slot_ids == move)
            path.append(action)
            node = apply_action(node, action)
        results.append((score if actor == side else -score, _teams(node, side), tuple(path)))
    return _three(sorted(results, key=lambda row: row[0], reverse=actor == side))


def solve(state: dict[str, Any], pack: KnowledgePack, profile: UserProfile) -> dict[str, Any]:
    """Compute Top-3 personalized legal BP recommendations with explanations and skeleton alerts."""
    node, rosters, history = _prepare(state)
    side = int(state["side"])
    locked: list[list[int]] = [[], []]
    for rule, heroes in zip(BP_RULES, state["steps"]):
        if rule.action_code:
            locked[rule.target_side].extend(heroes)

    ev = PersonalizedEvaluator(
        {a["slot_id"]: a for team in rosters.values() for a in team},
        int(state["map"]),
        side,
        pack,
        profile,
    )
    enemy_used = mask_of(node, 1 - side) | mask_of(node, 1 - side, False)
    enemy_pool_heroes = {ev.ids[a] for a in ev.box[1 - side] if not enemy_used & (1 << (a % SLOT_STRIDE))}
    graybox_risks = ev.enemy_graybox_warnings(enemy_pool_heroes)
    bait_status = ev.bait_telemetry(node)

    if node.complete:
        own_slots, enemy_slots = _teams(node, side)
        alerts, tip = analyze_skeletons(node, own_slots, ev, pack)
        final = dict(
            own=locked[side],
            opponent=locked[1 - side],
            current=None,
            next_own=None,
            score_base=round(ev.base_compare(own_slots, enemy_slots), 4),
            score_personalized=round(ev.compare(own_slots, enemy_slots), 4),
            reasons=ev.explain_scenario(node, None, own_slots, enemy_slots),
            skeleton_alerts=alerts,
            tactical_tip=tip,
        )
        return dict(
            complete=True,
            sequence=20,
            current=None,
            next_own=None,
            scenarios=[final],
            bait_status=bait_status,
            enemy_graybox_risks=graybox_risks,
            preset=profile.preset,
            tolerance=profile.tolerance,
        )

    engine = _ending if node.sequence >= 11 and all(state["steps"]) else _opening
    branches = engine(node, rosters, side, ev)

    def describe(move):
        if move is None:
            return None
        return dict(
            action=move.action_type,
            own=move.active_side == side,
            heroes=[ev.ids[i] for i in move.slot_ids],
            names=[pack.hero_name(ev.ids[i]) for i in move.slot_ids],
        )

    scenarios = []
    for value, pair, path in branches:
        order_lists = [team.copy() for team in locked]
        witness = history.copy()
        for move in path:
            pick = move.action_type == "Pick"
            witness.append(
                dict(
                    sequence=move.sequence,
                    side=move.active_side,
                    action=move.action_type,
                    slot_ids=move.slot_ids,
                )
            )
            if pick:
                order_lists[move.target_side].extend(ev.ids[i] for i in move.slot_ids)
        checked = validate_action_history(witness, rosters)
        if (
            not checked.valid
            or not checked.complete
            or _teams(checked.state, side) != pair
            or not isfinite(value)
            or not isclose(value, ev.compare(*pair), abs_tol=1e-10)
        ):
            raise ValueError("Recommended lineup failed full 20-step legality/score verification.")
        own_slots, enemy_slots = pair
        cur_info = describe(path[0])
        reply = next((a for a in path if a.active_side == side), None) if path[0].active_side != side else None
        own_ban_move = next((a for a in path if a.active_side == side and a.action_type == "Ban"), None)
        own_pick_move = next((a for a in path if a.active_side == side and a.action_type == "Pick"), None)
        alerts, tip = analyze_skeletons(node, own_slots, ev, pack)
        scenarios.append(
            dict(
                own=order_lists[side],
                opponent=order_lists[1 - side],
                current=cur_info,
                next_own=describe(reply),
                own_ban=describe(own_ban_move),
                own_pick=describe(own_pick_move),
                score_base=round(ev.base_compare(own_slots, enemy_slots), 4),
                score_personalized=round(value, 4),
                reasons=ev.explain_scenario(node, cur_info, own_slots, enemy_slots),
                skeleton_alerts=alerts,
                tactical_tip=tip,
            )
        )
    return dict(
        complete=False,
        sequence=node.sequence,
        active_side=BP_RULES[node.sequence - 1].active_side,
        own_turn=BP_RULES[node.sequence - 1].active_side == side,
        current=scenarios[0]["current"],
        next_own=scenarios[0]["next_own"],
        scenarios=scenarios,
        bait_status=bait_status,
        enemy_graybox_risks=graybox_risks,
        preset=profile.preset,
        tolerance=profile.tolerance,
    )


def solve_dual_modes(state: dict[str, Any], pack: KnowledgePack, profile: UserProfile) -> dict[str, Any]:
    """Return two clean recommendations: 'basic' (formulaic/easy) and 'advanced' (high-skill ceiling).

    In evaluator.py, steady_factor = 0.5 - tolerance:
    - Low tolerance (0.12 -> steady_factor +0.38): rewards tank/healer/dispel safety and penalizes high-complexity kits.
    - High tolerance (0.88 -> steady_factor -0.38): rewards high-ceiling combo, rush, and skill-intensive kits.
    """
    from dataclasses import replace

    basic_profile = replace(profile, tolerance=0.12)
    adv_profile = replace(profile, tolerance=0.88)
    basic_res = solve(state, pack, basic_profile)
    adv_res = solve(state, pack, adv_profile)

    def _pick_summary(res: dict[str, Any], idx: int = 0) -> dict[str, Any]:
        sc = (res.get("scenarios") or [{}])[idx]
        cur = sc.get("current") or {}
        cur_own_action = cur.get("action") if cur.get("own") else None
        return {
            "complete": bool(res.get("complete")),
            "sequence": res.get("sequence"),
            "own_turn": res.get("own_turn"),
            "current_own_action": cur_own_action,
            "current": sc.get("current"),
            "own_ban": sc.get("own_ban"),
            "own_pick": sc.get("own_pick"),
            "own": sc.get("own") or [],
        }

    basic_card = _pick_summary(basic_res, 0)
    adv_scenarios = adv_res.get("scenarios") or []
    adv_idx = 0
    if len(adv_scenarios) > 1:
        b_key = (
            tuple((basic_card.get("own_ban") or {}).get("heroes") or ()),
            tuple((basic_card.get("own_pick") or {}).get("heroes") or ()),
        )
        a_key = (
            tuple((adv_scenarios[0].get("own_ban") or {}).get("heroes") or ()),
            tuple((adv_scenarios[0].get("own_pick") or {}).get("heroes") or ()),
        )
        if b_key == a_key and set(basic_card["own"]) == set(adv_scenarios[0].get("own") or []):
            s0_val = float(adv_scenarios[0].get("score_personalized", 0.0))
            s1_val = float(adv_scenarios[1].get("score_personalized", 0.0))
            if (s0_val - s1_val) <= 0.08:
                adv_idx = 1
    adv_card = _pick_summary(adv_res, adv_idx)

    return {
        "complete": bool(basic_res.get("complete")),
        "sequence": basic_res.get("sequence"),
        "active_side": basic_res.get("active_side"),
        "own_turn": basic_res.get("own_turn"),
        "basic": basic_card,
        "advanced": adv_card,
        # Keep scenarios for API backwards compatibility.
        "scenarios": basic_res.get("scenarios") or [],
    }
