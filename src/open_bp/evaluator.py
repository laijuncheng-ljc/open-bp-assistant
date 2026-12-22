"""Personalized BP draft evaluator."""

from __future__ import annotations

from itertools import combinations
from typing import Any

from .knowledge import KnowledgePack, feature_key
from .profile import TIER_LABELS, UserProfile
from .rules import BP_RULES
from .state import BPState, SLOT_STRIDE


TIER_PICK_DELTA: dict[str, float] = {
    "core": 0.45,
    "playable": 0.0,
    "fallback": -0.55,
    "pure_bait": -12.0,
}

MUST_BAN_THREAT_BOOST = 1.2


def slots(mask: int, side: int):
    while mask:
        bit = mask & -mask
        yield side * SLOT_STRIDE + bit.bit_length() - 1
        mask ^= bit


def mask_of(node: BPState, side: int, picked: bool = True) -> int:
    if picked:
        return node.picked_1 if side else node.picked_0
    return node.banned_1 if side else node.banned_0


class PersonalizedEvaluator:
    """Base statistical evaluator fused with user box tiers, variants, presets, and overlay rules."""

    def __init__(
        self,
        roster_entries: dict[int, dict[str, Any]],
        map_id: int,
        own_side: int,
        pack: KnowledgePack,
        profile: UserProfile,
    ):
        self.pack = pack
        self.profile = profile
        self.own_side = int(own_side)
        self.data = data = pack.weights
        self.ids = {a: int(row["hero_id"]) for a, row in roster_entries.items()}
        self.box = [tuple(sorted(a for a in roster_entries if a // SLOT_STRIDE == s)) for s in (0, 1)]
        self.index = {a: data["index"].get(h) for a, h in self.ids.items()}
        self.mid = str(int(map_id))
        self.map_id_int = int(map_id)
        self.ctx_hash = data["ctx_hash"]
        self.rel_hash = data["rel_hash"]
        self.base: list[list[float]] = []

        for i, r in enumerate(BP_RULES):
            k = r.action_code
            phase = 0 if i < 5 else 1 if i < 13 else 2
            keys = (
                feature_key(f"c:0:{k}"),
                feature_key(f"c:1:{k}/{phase}"),
                feature_key(f"c:2:{k}/{r.target_side}"),
                feature_key(f"c:3:{i}"),
                feature_key(f"c:4:{k}/{self.mid}"),
            )
            rows = [self.ctx_hash[kh] for kh in keys if kh in self.ctx_hash]
            self.base.append([sum(row[j] for row in rows) for j in range(len(data["heroes"]))])

        singles = data["maps"].get(self.mid)
        if singles is None:
            singles = [sum(x) / len(x) for x in zip(*data["maps"].values())]
        rel = self.rel_hash
        self.single: dict[int, float] = {}
        self.roles: dict[int, int] = {}
        self.ally: dict[tuple[int, int], float] = {}
        self.counter: dict[tuple[int, int], float] = {}

        for a, h in self.ids.items():
            j = self.index[a]
            if h >= 900000:
                self.single[a] = -12.0
                self.roles[a] = 0
                for b in self.ids:
                    if a // SLOT_STRIDE == b // SLOT_STRIDE:
                        self.ally[a, b] = 0.0
                    else:
                        self.counter[a, b] = 0.0
                continue
            seen = j is not None and data["tier_rank"][j] > 0
            self.single[a] = singles[j] if seen else rel.get(feature_key(f"r:hero:{h}"), -0.08)
            self.roles[a] = int(data["role_bits"][j]) if j is not None else 0
            for b, hb in self.ids.items():
                x, y = str(h), str(hb)
                pair_tag = "|".join(sorted((x, y)))
                if a // SLOT_STRIDE == b // SLOT_STRIDE:
                    l = self.index[b]
                    self.ally[a, b] = (
                        data["pair"][j][l]
                        if seen and l is not None and data["tier_rank"][l] > 0
                        else rel.get(feature_key(f"r:ally:{pair_tag}"), 0.0)
                    )
                else:
                    self.counter[a, b] = (
                        (1 if x < y else -1) * rel.get(feature_key(f"r:counter:{pair_tag}"), 0.0)
                        if x != y
                        else 0.0
                    )

        self.cover = [
            sum(v for i, v in enumerate(data["risk"]) if bits & (1 << i))
            for bits in range(1 << len(data["risk"]))
        ]

        # Precompute personalization structures for fast inner-loop scoring.
        preset = pack.presets_by_id.get(profile.preset) or (pack.presets[0] if pack.presets else {})
        self.preset_name = str(preset.get("name") or "均衡变阵")
        self.preset_tag_weights: dict[str, float] = {
            str(k): float(v) for k, v in (preset.get("tag_weights") or {}).items()
        }
        self.tolerance = float(profile.tolerance)
        self.must_ban_set = set(int(h) for h in profile.must_ban)

        self.effective_tags: dict[int, set[str]] = {}
        self.complexity: dict[int, float] = {}
        self.variant_single_delta: dict[int, float] = {}
        self.variant_synergy: dict[int, dict[str, float]] = {}
        self.variant_counter: dict[int, dict[str, float]] = {}
        self.hero_tier: dict[int, str] = {}
        self.hero_variants: dict[int, list[str]] = {}

        for a, h in self.ids.items():
            is_own = (a // SLOT_STRIDE) == self.own_side
            if is_own:
                cfg = profile.hero_config(h)
                vids = list(cfg.variants)
                tier = cfg.tier
            else:
                vids = []
                tier = "playable"
            tags, comp = pack.effective_hero_tags(h, vids)
            self.effective_tags[a] = tags
            self.complexity[a] = comp
            self.hero_tier[a] = tier
            self.hero_variants[a] = vids

            s_delta = 0.0
            syn: dict[str, float] = {}
            cnt: dict[str, float] = {}
            for vid in vids:
                spec = pack.variants_by_id.get(vid)
                if not spec:
                    continue
                if not spec.get("universal") and h not in [int(x) for x in spec.get("applies_to_heroes") or []]:
                    continue
                s_delta += float(spec.get("single_delta", 0.0))
                for tk, tv in (spec.get("synergy_with_tags") or {}).items():
                    syn[tk] = syn.get(tk, 0.0) + float(tv)
                for tk, tv in (spec.get("counter_with_tags") or {}).items():
                    cnt[tk] = cnt.get(tk, 0.0) + float(tv)
            self.variant_single_delta[a] = s_delta
            self.variant_synergy[a] = syn
            self.variant_counter[a] = cnt

    def _base_logits(self, node: BPState) -> dict[int, float]:
        """Pure base model logits (completely blind to user private tiers/variants)."""
        i = node.sequence - 1
        rule = BP_RULES[i]
        s, k = rule.target_side, rule.action_code
        remaining: list[list[int]] = []
        chosen: list[list[int]] = []
        banned: list[list[int]] = []
        for team in (s, 1 - s):
            used = mask_of(node, team) | mask_of(node, team, False)
            remaining.append([a for a in self.box[team] if not used & (1 << (a % SLOT_STRIDE))])
            chosen.append(list(slots(mask_of(node, team), team)))
            banned.append(list(slots(mask_of(node, team, False), team)))
        groups = chosen + banned + [remaining[1]]
        rows = [self.base[i]]
        for j, group in enumerate(groups, 5):
            for slot in group:
                row = self.ctx_hash.get(feature_key(f"c:{j}:{k}/{self.ids[slot]}"))
                if row is not None:
                    rows.append(row)
        other = [{self.ids[a] for a in group} for group in (remaining[1], chosen[1], banned[1])]
        shared = self.data["shared"][8 * k : 8 * k + 3]
        scores: dict[int, float] = {}
        for a in remaining[0]:
            if self.ids[a] >= 900000:
                scores[a] = -10.0
                continue
            idx = self.index[a]
            if idx is not None:
                score = sum(row[idx] for row in rows)
            else:
                score = -0.25 if feature_key(f"r:hero:{self.ids[a]}") in self.rel_hash else -0.65
            scores[a] = score + sum(v for v, heroes in zip(shared, other) if self.ids[a] in heroes)
        return scores

    def logits(self, node: BPState) -> dict[int, float]:
        """Return base model logits — strictly preserves opponent perception of bait heroes."""
        return self._base_logits(node)

    def order(self, node: BPState, actions):
        """Order legal moves for beam search.

        - Opponent turns: strictly use pure base logits so enemy bans still target bait heroes.
        - Own picks: push pure_bait heroes to the back so playable heroes get full search coverage.
        - Own bans: gently boost user's must_ban nemeses.
        """
        if len(actions) < 2:
            return actions
        rule = BP_RULES[node.sequence - 1]
        base_logits = self._base_logits(node)
        target = actions[0].target_side
        mates = tuple(slots(mask_of(node, target), target))
        enemies = tuple(slots(mask_of(node, 1 - target), 1 - target))
        is_own_turn = rule.active_side == self.own_side

        scores: dict[int, float] = {}
        for a, p in base_logits.items():
            s = p + self.single[a] + sum(self.ally[a, b] for b in mates) + sum(self.counter[a, b] for b in enemies)
            if is_own_turn and rule.action_type == "Pick":
                tier = self.hero_tier[a]
                s += TIER_PICK_DELTA[tier]
                s += self.variant_single_delta[a]
                # Reward preset alignment lightly during move ordering.
                for tag in self.effective_tags[a]:
                    s += self.preset_tag_weights.get(tag, 0.0) * 0.5
            elif is_own_turn and rule.action_type == "Ban":
                if self.ids[a] in self.must_ban_set:
                    s += MUST_BAN_THREAT_BOOST
            scores[a] = s

        def key(action):
            ids = action.slot_ids
            strength = sum(scores[a] for a in ids)
            if len(ids) == 2:
                strength += self.ally[ids]
            return -strength, ids

        return sorted(actions, key=key)

    def base_team(self, members: tuple[int, ...]) -> float:
        roles = 0
        for a in members:
            roles |= self.roles[a]
        return (
            sum(self.single[a] for a in members)
            + self.cover[roles]
            + sum(self.ally[p] for p in combinations(members, 2))
        )

    def _own_personal_delta(self, members: tuple[int, ...]) -> float:
        if not members:
            return 0.0
        delta = 0.0
        tag_counts: dict[str, int] = {}
        for a in members:
            delta += TIER_PICK_DELTA[self.hero_tier[a]]
            delta += self.variant_single_delta[a]
            for tag in self.effective_tags[a]:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1

        # Preset tag weighting (capped softly at 2 providers to avoid mono-tag distortion).
        for tag, w in self.preset_tag_weights.items():
            cnt = tag_counts.get(tag, 0)
            if cnt:
                delta += w * min(cnt, 2) * 0.5

        # Variant synergy across teammates.
        for a in members:
            syn = self.variant_synergy[a]
            if not syn:
                continue
            other_tags: set[str] = set()
            for b in members:
                if b != a:
                    other_tags.update(self.effective_tags[b])
            for tk, tv in syn.items():
                if tk in other_tags:
                    delta += tv
            # Special tactical check: reduced_burst variant without any burst/single_target teammate.
            if "reduced_burst" in self.effective_tags[a]:
                if "burst" not in other_tags and "single_target" not in other_tags:
                    delta -= 0.25

        # Forgiveness / tolerance slider:
        # Low tolerance (steady) rewards tank+healer+dispel safety and penalizes high-complexity kits.
        # High tolerance (ceiling) rewards burst/rush/combo ceiling.
        steady_factor = 0.5 - self.tolerance  # [+0.5 steady ... -0.5 ceiling]
        avg_complexity = sum(self.complexity[a] for a in members) / len(members)
        safety_bits = (
            (1 if tag_counts.get("tank", 0) >= 1 else 0)
            + (1 if tag_counts.get("healer", 0) >= 1 else 0)
            + (1 if tag_counts.get("dispel", 0) >= 1 else 0)
        )
        delta += steady_factor * (safety_bits * 0.12 - (avg_complexity - 0.5) * 0.65)
        if tag_counts.get("high_variance", 0):
            delta -= steady_factor * 0.12 * min(tag_counts["high_variance"], 2)
        return delta

    def _enemy_personal_delta(self, members: tuple[int, ...]) -> float:
        boost = 0.0
        for a in members:
            if self.ids[a] in self.must_ban_set:
                boost += MUST_BAN_THREAT_BOOST
        return boost

    def _cross_personal_delta(self, own_team: tuple[int, ...], enemy_team: tuple[int, ...]) -> float:
        delta = 0.0
        own_heroes = {self.ids[a] for a in own_team}
        enemy_heroes = {self.ids[a] for a in enemy_team}
        own_tags: set[str] = set()
        enemy_tags: set[str] = set()
        for a in own_team:
            own_tags.update(self.effective_tags[a])
        for b in enemy_team:
            enemy_tags.update(self.effective_tags[b])

        for a in own_team:
            cnt = self.variant_counter[a]
            for tk, tv in cnt.items():
                if tk in enemy_tags:
                    delta += tv

        # Apply user overlay rules (each clamped to [-2, +2]).
        for rule in self.profile.rules_overlay:
            if self._rule_matches(rule.when, own_heroes, enemy_heroes, own_tags, enemy_tags):
                delta += float(rule.effect.get("delta", 0.0))
        return delta

    def _rule_matches(
        self,
        when: dict[str, Any],
        own_heroes: set[int],
        enemy_heroes: set[int],
        own_tags: set[str],
        enemy_tags: set[str],
    ) -> bool:
        if not when:
            return False
        if when.get("map_ids") and self.map_id_int not in when["map_ids"]:
            return False
        if when.get("own_has_heroes") and not all(h in own_heroes for h in when["own_has_heroes"]):
            return False
        if when.get("own_lacks_heroes") and any(h in own_heroes for h in when["own_lacks_heroes"]):
            return False
        if when.get("enemy_has_heroes") and not all(h in enemy_heroes for h in when["enemy_has_heroes"]):
            return False
        if when.get("own_has_tags") and not all(t in own_tags for t in when["own_has_tags"]):
            return False
        if when.get("enemy_has_tags") and not all(t in enemy_tags for t in when["enemy_has_tags"]):
            return False
        return True

    def team(self, members: tuple[int, ...]) -> float:
        base = self.base_team(members)
        if not members:
            return base
        team_side = members[0] // SLOT_STRIDE
        if team_side == self.own_side:
            return base + self._own_personal_delta(members)
        return base + self._enemy_personal_delta(members)

    def base_compare(self, side_a: tuple[int, ...], side_b: tuple[int, ...]) -> float:
        return (
            self.base_team(side_a)
            - self.base_team(side_b)
            + sum(self.counter[a, b] for a in side_a for b in side_b)
        )

    def compare(self, side_a: tuple[int, ...], side_b: tuple[int, ...]) -> float:
        """Strictly antisymmetric comparison: compare(a, b) == -compare(b, a)."""
        base_diff = self.team(side_a) - self.team(side_b) + sum(self.counter[a, b] for a in side_a for b in side_b)
        if not side_a or not side_b:
            return base_diff
        a_is_own = (side_a[0] // SLOT_STRIDE) == self.own_side
        b_is_own = (side_b[0] // SLOT_STRIDE) == self.own_side
        if a_is_own and not b_is_own:
            return base_diff + self._cross_personal_delta(side_a, side_b)
        if b_is_own and not a_is_own:
            return base_diff - self._cross_personal_delta(side_b, side_a)
        return base_diff

    def bait_telemetry(self, node: BPState) -> list[dict[str, Any]]:
        """Report how strongly the opponent's base model still prioritizes banning our pure_bait heroes."""
        used = mask_of(node, self.own_side) | mask_of(node, self.own_side, False)
        available_own = [a for a in self.box[self.own_side] if not used & (1 << (a % SLOT_STRIDE))]
        bait_slots = [a for a in available_own if self.hero_tier[a] == "pure_bait"]
        if not bait_slots:
            return []

        # Compute base ban logit scores as seen by opponent at this node or next opposing ban step.
        ban_seq = next(
            (r.sequence for r in BP_RULES[node.sequence - 1 :] if r.action_type == "Ban" and r.target_side == self.own_side),
            None,
        )
        if ban_seq is None:
            return [
                {
                    "hero_id": self.ids[a],
                    "name": self.pack.hero_name(self.ids[a]),
                    "star": self.profile.hero_config(self.ids[a]).star,
                    "rank": None,
                    "total_available": len(available_own),
                    "high_deterrence": False,
                }
                for a in bait_slots
            ]
        # Build proxy ban logits using the base weights row for that ban step.
        i = ban_seq - 1
        r = BP_RULES[i]
        k = r.action_code
        chosen_own = list(slots(mask_of(node, self.own_side), self.own_side))
        banned_own = list(slots(mask_of(node, self.own_side, False), self.own_side))
        chosen_en = list(slots(mask_of(node, 1 - self.own_side), 1 - self.own_side))
        banned_en = list(slots(mask_of(node, 1 - self.own_side, False), 1 - self.own_side))
        used_en = mask_of(node, 1 - self.own_side) | mask_of(node, 1 - self.own_side, False)
        rem_en = [a for a in self.box[1 - self.own_side] if not used_en & (1 << (a % SLOT_STRIDE))]
        rows = [self.base[i]]
        for j, group in enumerate([chosen_own, chosen_en, banned_own, banned_en, rem_en], 5):
            for slot in group:
                row = self.ctx_hash.get(feature_key(f"c:{j}:{k}/{self.ids[slot]}"))
                if row is not None:
                    rows.append(row)
        scores = {}
        for a in available_own:
            idx = self.index[a]
            scores[a] = sum(row[idx] for row in rows) if idx is not None else 0.0

        ordered = sorted(available_own, key=lambda a: (-scores[a], a))
        rank_map = {a: idx + 1 for idx, a in enumerate(ordered)}
        return [
            {
                "hero_id": self.ids[a],
                "name": self.pack.hero_name(self.ids[a]),
                "star": self.profile.hero_config(self.ids[a]).star,
                "rank": rank_map[a],
                "total_available": len(available_own),
                "high_deterrence": rank_map[a] <= 3,
                "summary": f"对手视角威胁第 {rank_map[a]}/{len(available_own)} 位（仍具吸 Ban 威慑）",
            }
            for a in bait_slots
        ]

    def enemy_graybox_warnings(self, enemy_pool_heroes: set[int]) -> list[dict[str, Any]]:
        warnings: list[dict[str, Any]] = []
        seen = set()
        for hid in sorted(enemy_pool_heroes):
            for risk in self.pack.graybox_risks.get(hid, []):
                key = (hid, risk.get("title"))
                if key in seen:
                    continue
                seen.add(key)
                warnings.append(
                    {
                        "hero_id": hid,
                        "name": self.pack.hero_name(hid),
                        "title": risk.get("title"),
                        "risk_level": risk.get("risk_level", "medium"),
                        "note": risk.get("note", ""),
                    }
                )
        return warnings

    def explain_scenario(
        self,
        node: BPState,
        action_info: dict[str, Any] | None,
        own_slots: tuple[int, ...],
        enemy_slots: tuple[int, ...],
    ) -> list[str]:
        reasons: list[str] = []
        own_heroes = {self.ids[a] for a in own_slots}
        enemy_heroes = {self.ids[a] for a in enemy_slots}
        own_tags: set[str] = set()
        enemy_tags: set[str] = set()
        for a in own_slots:
            own_tags.update(self.effective_tags[a])
        for b in enemy_slots:
            enemy_tags.update(self.effective_tags[b])

        if action_info and action_info.get("heroes"):
            act_heroes = [int(h) for h in action_info["heroes"]]
            if action_info["action"] == "Pick" and action_info["own"]:
                for hid in act_heroes:
                    cfg = self.profile.hero_config(hid)
                    name = self.pack.hero_name(hid)
                    if cfg.tier == "core":
                        reasons.append(f"优先拿到【{TIER_LABELS['core']}】{name}")
                    elif cfg.tier == "fallback":
                        reasons.append(f"局势需要补入【{TIER_LABELS['fallback']}】{name}")
                    elif cfg.tier == "pure_bait":
                        reasons.append(f"注意：可用人选极少，被迫选用【{TIER_LABELS['pure_bait']}】{name}")
                    for vid in cfg.variants:
                        spec = self.pack.variants_by_id.get(vid)
                        if spec:
                            reasons.append(f"配装生效：{spec['label']}")
            elif action_info["action"] == "Ban" and action_info["own"]:
                for hid in act_heroes:
                    if hid in self.must_ban_set:
                        reasons.append(f"命中你的必 Ban 红线：{self.pack.hero_name(hid)}")

        # Variant synergy / reduced burst explanation.
        for a in own_slots:
            hid = self.ids[a]
            name = self.pack.hero_name(hid)
            other_tags = set()
            for b in own_slots:
                if b != a:
                    other_tags.update(self.effective_tags[b])
            if "reduced_burst" in self.effective_tags[a]:
                if "burst" in other_tags or "single_target" in other_tags:
                    reasons.append(f"{name} 携带低斩杀长手件，阵容已配高爆发/单点补刀")
                else:
                    reasons.append(f"警告：{name} 低斩杀长手件缺少爆发补刀队友")
            if "wind_enabler" in self.effective_tags[a] and "rush" in other_tags:
                reasons.append(f"{name} 天女提速轴已与突进队友形成联动")

        # Overlay rule hits.
        for rule in self.profile.rules_overlay:
            if self._rule_matches(rule.when, own_heroes, enemy_heroes, own_tags, enemy_tags):
                d = float(rule.effect.get("delta", 0.0))
                reasons.append(f"命中个人规则「{rule.description}」({d:+.2f})")

        # Tolerance hint.
        if self.tolerance <= 0.30:
            reasons.append(f"按「{self.preset_name} · 稳健容错」偏好筛选")
        elif self.tolerance >= 0.70:
            reasons.append(f"按「{self.preset_name} · 高上限博弈」偏好筛选")
        else:
            reasons.append(f"基于「{self.preset_name}」预设与模型基线综合排序")

        # Bait deterrence notice.
        bait_info = [b for b in self.bait_telemetry(node) if b.get("high_deterrence")]
        if bait_info:
            names = "、".join(b["name"] for b in bait_info[:2])
            reasons.append(f"假核威慑生效：{names} 仍排对手 Ban 威胁前 3")

        return reasons[:6]
