"""AND/OR tactical skeleton reachability and opponent double-ban cut warnings."""

from __future__ import annotations

from typing import Any

from .evaluator import PersonalizedEvaluator, mask_of
from .knowledge import KnowledgePack
from .rules import BP_RULES
from .state import BPState, SLOT_STRIDE


def _provider_matches(slot: int, req: dict[str, Any], ev: PersonalizedEvaluator) -> bool:
    hid = ev.ids[slot]
    hero_list = {int(h) for h in req.get("hero_ids") or []}
    tag_list = set(req.get("tags") or [])
    if hid in hero_list:
        return True
    if tag_list and (ev.effective_tags[slot] & tag_list):
        return True
    return False


def analyze_skeletons(
    node: BPState,
    own_team_slots: tuple[int, ...],
    ev: PersonalizedEvaluator,
    pack: KnowledgePack,
) -> tuple[list[dict[str, Any]], str]:
    """Evaluate active AND/OR skeletons for the projected five and flag double-ban cut risks.

    Returns (alerts, best_opening_tip).
    """
    own_side = ev.own_side
    picked_mask = mask_of(node, own_side, True)
    used_mask = picked_mask | mask_of(node, own_side, False)
    picked_now = [a for a in ev.box[own_side] if picked_mask & (1 << (a % SLOT_STRIDE))]
    # Exclude pure_bait heroes from usable backup providers.
    available_now = [
        a
        for a in ev.box[own_side]
        if not (used_mask & (1 << (a % SLOT_STRIDE))) and ev.hero_tier[a] != "pure_bait"
    ]
    next_enemy_ban = next(
        (r for r in BP_RULES[node.sequence - 1 :] if r.action_type == "Ban" and r.target_side == own_side),
        None,
    )
    ban_count = next_enemy_ban.target_count if next_enemy_ban else 0

    alerts: list[dict[str, Any]] = []
    best_tip = ""

    for sk in pack.skeletons:
        reqs = sk.get("requirements") or []
        if not reqs:
            continue
        # Verify projected five satisfies every requirement with distinct bodies.
        used_bodies: set[int] = set()
        proj_ok = True
        for req in reqs:
            match = next((a for a in own_team_slots if a not in used_bodies and _provider_matches(a, req, ev)), None)
            if match is None:
                proj_ok = False
                break
            used_bodies.add(match)
        if not proj_ok:
            continue

        if not best_tip:
            best_tip = str(sk.get("opening_tip") or "")

        # Check whether any requirement is currently fragile (can be severed by opponent's next ban turn).
        fragile: list[dict[str, Any]] = []
        for req in reqs:
            if any(_provider_matches(a, req, ev) for a in picked_now):
                continue
            backups = [a for a in available_now if _provider_matches(a, req, ev)]
            if ban_count > 0 and len(backups) <= ban_count:
                fragile.append(
                    {
                        "label": req.get("label", "关键职责"),
                        "backup_names": [pack.hero_name(ev.ids[a]) for a in backups],
                        "ban_count": ban_count,
                    }
                )

        if fragile:
            f0 = fragile[0]
            names = "、".join(f0["backup_names"]) or "无"
            alerts.append(
                {
                    "skeleton_id": sk["id"],
                    "skeleton_name": sk["name"],
                    "severity": "warning",
                    "message": f"「{sk['name']}」的{f0['label']}仅剩 {len(f0['backup_names'])} 个可用支点（{names}），对手下回合{ban_count}禁可切断此路线",
                }
            )
        else:
            alerts.append(
                {
                    "skeleton_id": sk["id"],
                    "skeleton_name": sk["name"],
                    "severity": "ok",
                    "message": f"「{sk['name']}」结构完整，暂不受单轮双禁直接切断",
                }
            )

    if not best_tip:
        preset = pack.presets_by_id.get(ev.profile.preset) or {}
        best_tip = str(preset.get("style_hint") or "稳住关键功能位与后继收割衔接，注意对手配装分叉。")

    # Sort warnings first, keep top 3 concise alerts.
    alerts.sort(key=lambda item: 0 if item["severity"] == "warning" else 1)
    return alerts[:3], best_tip
