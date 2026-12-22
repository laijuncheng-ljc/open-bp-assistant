"""Interactive 3-question mock BP calibration drills (works with or without an LLM)."""

from __future__ import annotations

from typing import Any

from .knowledge import KnowledgePack
from .profile import UserProfile
from .solver import solve


def _build_opponent_box(pack: KnowledgePack, preferred: list[int], own_box: list[int]) -> list[int]:
    """Assemble a legal 15-hero opponent roster prioritizing archetype heroes."""
    valid_heroes = [int(h) for h in pack.weights["heroes"]]
    chosen: list[int] = []
    seen: set[int] = set()
    for hid in preferred + [37, 99261, 99293, 99291, 99281, 99285, 99283, 99272, 99287, 99290, 99237, 99273, 99242, 99294, 99264, 99225, 99248, 29] + valid_heroes:
        if hid in pack.weights["index"] and hid not in seen:
            seen.add(hid)
            chosen.append(hid)
            if len(chosen) == 15:
                break
    return chosen


def generate_drills(pack: KnowledgePack, profile: UserProfile) -> list[dict[str, Any]]:
    """Create 3 realistic calibration drill scenarios tailored to the user's own box."""
    own_box = list(profile.own_box)
    if len(own_box) != 15:
        own_box = pack.sample_draft(0)["boxes"][0]

    archetypes = [
        {
            "id": "drill_rush",
            "title": "考题 1 · 对阵高速莽阵",
            "description": "对手拥有多名突进强开核与提速支点，考验你面对快攻时的首禁 / 首选偏好。",
            "enemy_tags": ["rush"],
            "map_id": 18,
            "own_side": 0,
            "preferred": [99285, 99281, 99283, 99273, 99242, 99272, 99237, 67, 99216, 99293, 99291, 99261, 37, 99287, 99244],
            "prior_steps": [[own_box[0]]],  # Step 1: opponent bans user's slot 0 -> user's turn at step 2
        },
        {
            "id": "drill_turtle",
            "title": "考题 2 · 对阵阵地龟阵",
            "description": "对手护卫与续航齐全，考验你是优先破坦单点，还是继续拿拉扯消耗位。",
            "enemy_tags": ["tank", "healer"],
            "map_id": 15,
            "own_side": 1,
            "preferred": [37, 99294, 122, 99293, 29, 100, 99232, 99287, 99264, 99291, 99261, 99290, 99225, 99237, 99272],
            "prior_steps": [],  # Step 1: user is second hand -> first ban on opponent box
        },
        {
            "id": "drill_balanced",
            "title": "考题 3 · 常规首pick 博弈",
            "description": "均衡对抗局，刚互换完首禁进入你的第 3 手首选，验证助手给你的首选顺位是否顺手。",
            "enemy_tags": ["control"],
            "map_id": 12,
            "own_side": 0,
            "preferred": [99290, 99287, 99261, 99293, 99285, 99291, 99281, 37, 99272, 99283, 99237, 99273, 99225, 99251, 99294],
            "prior_steps": [[own_box[0]], [99287]],  # Step 3: first pick for own side 0
        },
    ]

    drills: list[dict[str, Any]] = []
    for arch in archetypes:
        enemy_box = _build_opponent_box(pack, arch["preferred"], own_box)
        boxes = [own_box, enemy_box] if arch["own_side"] == 0 else [enemy_box, own_box]
        # Ensure prior steps only reference valid heroes present in the target boxes.
        steps: list[list[int]] = []
        if arch["id"] == "drill_rush":
            # Step 1 bans side 0 (own_box)
            steps = [[own_box[0]]]
        elif arch["id"] == "drill_turtle":
            steps = []
        else:
            # Step 1 bans side 0 (own_box); step 2 bans side 1 (enemy_box)
            steps = [[own_box[0]], [enemy_box[0]]]

        state = {
            "map": arch["map_id"],
            "side": arch["own_side"],
            "boxes": boxes,
            "steps": steps,
        }
        rec = solve(state, pack, profile)
        top = rec["scenarios"][0]
        cur = top["current"] or {"action": "Pick", "heroes": [], "names": []}
        target_pool = enemy_box if cur["action"] == "Ban" else own_box
        used = {h for s in steps for h in s}
        alt_options = [
            {"hero_id": hid, "name": pack.hero_name(hid)}
            for hid in target_pool
            if hid not in used and hid not in (cur.get("heroes") or [])
        ]
        drills.append(
            {
                "id": arch["id"],
                "title": arch["title"],
                "description": arch["description"],
                "map_id": arch["map_id"],
                "map_name": pack.map_name(arch["map_id"]),
                "own_side": arch["own_side"],
                "enemy_tags": arch["enemy_tags"],
                "state": state,
                "recommended": {
                    "action": cur["action"],
                    "heroes": cur["heroes"],
                    "names": cur["names"],
                    "reasons": top.get("reasons", []),
                    "tactical_tip": top.get("tactical_tip", ""),
                },
                "alternatives": alt_options[:12],
            }
        )
    return drills


def build_deterministic_drill_patch(
    drill: dict[str, Any],
    chosen_hero_id: int | None,
    action_kind: str,
    note: str,
    pack: KnowledgePack,
) -> tuple[dict[str, Any], list[str]]:
    """Convert a mock drill correction into a safe bounded patch WITHOUT needing an LLM."""
    patch: dict[str, Any] = {}
    summary: list[str] = []
    if not chosen_hero_id or chosen_hero_id <= 0:
        return patch, ["已记录认同当前推荐，无需改动配置。"]

    hid = int(chosen_hero_id)
    hname = pack.hero_name(hid)
    enemy_tags = list(drill.get("enemy_tags") or [])

    if action_kind == "ban_must":
        patch["add_must_ban"] = [hid]
        summary.append(f"将 {hname} 加入必 Ban 红线")
    elif action_kind == "mark_bait":
        patch["hero_updates"] = {str(hid): {"tier": "pure_bait", "note": note[:120] or "模拟考题标记为纯骗 Ban 假核"}}
        summary.append(f"将 {hname} 移入【纯骗Ban假核】栏")
    elif action_kind == "mark_core":
        patch["hero_updates"] = {str(hid): {"tier": "core", "note": note[:120] or "模拟考题标记为顺手真核"}}
        summary.append(f"将 {hname} 移入【顺手真核】栏")
    else:
        # Default: add a bounded conditional rule favoring the chosen hero against this archetype.
        is_ban = (drill.get("recommended") or {}).get("action") == "Ban"
        rule_id = f"drill_{drill['id']}_{hid}"
        when = {"enemy_has_tags": enemy_tags} if enemy_tags else {}
        if is_ban:
            desc = f"面对{drill.get('title', '类似阵容')}时优先禁 {hname}"
            when["enemy_has_heroes"] = [hid]
            delta = -0.8
        else:
            desc = f"面对{drill.get('title', '类似阵容')}时优先选 {hname}"
            when["own_has_heroes"] = [hid]
            delta = 0.8
        if note.strip():
            desc = f"{desc}（{note.strip()[:40]}）"
        patch["add_rules"] = [
            {
                "id": rule_id,
                "description": desc,
                "when": when,
                "effect": {"delta": delta, "reason": "模拟 BP 考题校准"},
                "source": "mock_drill",
            }
        ]
        summary.append(f"新增条件规则：{desc} ({delta:+.2f})")
    return patch, summary
