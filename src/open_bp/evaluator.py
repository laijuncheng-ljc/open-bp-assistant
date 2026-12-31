"""Personalized BP draft evaluator."""

from __future__ import annotations

from itertools import combinations
import math
from operator import mul
from typing import Any

from .knowledge import KnowledgePack
from .profile import TIER_LABELS, UserProfile
from .rules import BP_RULES
from .state import BPState, SLOT_STRIDE


TIER_PICK_DELTA: dict[str, float] = {
    "core": 0.30,
    "playable": 0.0,
    "fallback": -0.55,
    "pure_bait": -12.0,
}

MUST_BAN_THREAT_BOOST = 1.2

# Validated meta co-pick pairs whose small-sample negative historical covariance is noise.
SYNERGISTIC_COPICK_FLOOR_PAIRS: frozenset[tuple[int, int]] = frozenset(
    {
        (37, 99291),
        (99229, 99237),
    }
)


def _role_bits_from_tags(tags: set[str]) -> int:
    bits = 0
    if "tank" in tags:
        bits |= 1
    if "healer" in tags:
        bits |= 2
    if tags & {"entry_enabler", "wind_carrier", "wind_enabler"}:
        bits |= 4
    if tags & {"long_range", "aoe", "control"}:
        bits |= 8
    if tags & {"burst", "single_target", "anti_guard"}:
        bits |= 16
    return bits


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
        self.d_lat = int(data["latent_dim"])
        step_map_dict = data["step_map"]
        if self.mid in step_map_dict:
            self.step_latents = step_map_dict[self.mid]
        else:
            self.step_latents = tuple(
                tuple(sum(col) / len(col) for col in zip(*(m[st] for m in step_map_dict.values())))
                for st in range(len(BP_RULES))
            )
        self.board_emb = data["board_emb"]
        self.w_out = data["w_out"]
        self.b_out = data["b_out"]
        self.cross_w = data["cross_w"]

        singles = data["maps"].get(self.mid)
        if singles is None:
            singles = [sum(x) / len(x) for x in zip(*data["maps"].values())]
        pair_mat = data["pair"]
        counter_mat = data["counter"]
        self.single: dict[int, float] = {}
        self.roles: dict[int, int] = {}
        self.ally: dict[tuple[int, int], float] = {}
        self.counter: dict[tuple[int, int], float] = {}
        self.proxies: dict[int, tuple[tuple[int, ...], float]] = {}

        for a, h in self.ids.items():
            if h >= 900000:
                continue
            j = self.index[a]
            seen = j is not None and data["tier_rank"][j] > 0
            if not seen:
                prof_spec = pack.hero_profiles.get(h) or {}
                raw_proxies = prof_spec.get("cold_start_proxies") or []
                p_idxs = tuple(
                    data["index"][int(ph)]
                    for ph in raw_proxies
                    if int(ph) in data["index"] and data["tier_rank"][data["index"][int(ph)]] > 0
                )
                if p_idxs:
                    p_scale = max(0.30, min(1.00, float(prof_spec.get("proxy_scale", 0.80))))
                    self.proxies[a] = (p_idxs, p_scale)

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
            if seen:
                self.single[a] = singles[j]
            elif a in self.proxies:
                p_idxs, p_scale = self.proxies[a]
                self.single[a] = p_scale * (sum(singles[p] for p in p_idxs) / len(p_idxs))
            else:
                self.single[a] = -0.08

            if j is not None:
                self.roles[a] = int(data["role_bits"][j])
            else:
                base_t = set((pack.hero_profiles.get(h) or {}).get("tags") or [])
                rb = _role_bits_from_tags(base_t)
                if rb == 0 and a in self.proxies:
                    rb = 31
                    for p in self.proxies[a][0]:
                        rb &= int(data["role_bits"][p])
                self.roles[a] = rb

            ally_rep_a = ((j,), 1.0) if seen else self.proxies.get(a)
            cnt_rep_a = ((j,), 1.0) if j is not None else self.proxies.get(a)

            for b, hb in self.ids.items():
                if hb >= 900000:
                    if a // SLOT_STRIDE == b // SLOT_STRIDE:
                        self.ally[a, b] = 0.0
                    else:
                        self.counter[a, b] = 0.0
                    continue
                l = self.index[b]
                seen_b = l is not None and data["tier_rank"][l] > 0
                if a // SLOT_STRIDE == b // SLOT_STRIDE:
                    ally_rep_b = ((l,), 1.0) if seen_b else self.proxies.get(b)
                    if ally_rep_a is not None and ally_rep_b is not None and h != hb:
                        ia_list, sa = ally_rep_a
                        ib_list, sb = ally_rep_b
                        val = (
                            (sa * sb)
                            * sum(pair_mat[ia][ib] for ia in ia_list for ib in ib_list)
                            / (len(ia_list) * len(ib_list))
                        )
                        pair_key = (h, hb) if h < hb else (hb, h)
                        if pair_key in SYNERGISTIC_COPICK_FLOOR_PAIRS and val < 0.0:
                            val = 0.0
                        self.ally[a, b] = val
                    else:
                        self.ally[a, b] = 0.0
                else:
                    cnt_rep_b = ((l,), 1.0) if l is not None else self.proxies.get(b)
                    if cnt_rep_a is not None and cnt_rep_b is not None and h != hb:
                        ia_list, sa = cnt_rep_a
                        ib_list, sb = cnt_rep_b
                        self.counter[a, b] = (
                            (sa * sb)
                            * sum(counter_mat[ia][ib] for ia in ia_list for ib in ib_list)
                            / (len(ia_list) * len(ib_list))
                        )
                    else:
                        self.counter[a, b] = 0.0

        max_slot = max(self.ids, default=31) + 1
        self._wp_builder = [0] * max_slot
        self._wp_finisher = [0] * max_slot
        self._wp_healer = [0] * max_slot
        self._wp_sustain = [0] * max_slot
        self._wp_tank = [0] * max_slot
        self._wp_rush = [0] * max_slot
        for a, h in self.ids.items():
            if h >= 900000:
                continue
            prof_h = pack.hero_profiles.get(h)
            has_prof = prof_h is not None
            b_tags = set((prof_h or {}).get("tags") or [])
            r_bits = self.roles.get(a, 0)
            self._wp_builder[a] = 1 if (b_tags & {"entry_enabler", "wind_enabler", "wind_carrier"} or (not has_prof and (r_bits & 4))) else 0
            self._wp_finisher[a] = 1 if (b_tags & {"burst", "single_target"} or (not has_prof and (r_bits & 16))) else 0
            self._wp_healer[a] = 1 if ("healer" in b_tags or (not has_prof and (r_bits & 2))) else 0
            self._wp_sustain[a] = 1 if (b_tags & {"healer", "dispel"} or (not has_prof and (r_bits & 2))) else 0
            self._wp_tank[a] = 1 if ("tank" in b_tags or (not has_prof and (r_bits & 1))) else 0
            self._wp_rush[a] = 1 if ("rush" in b_tags) else 0

        # Precompute verified meta synergy & anti-synergy tables per side for fast O(1) inner-loop scoring.
        self._synergy_weight: dict[tuple[int, int], float] = {}
        for item in pack.synergy_pairs:
            pair = item.get("pair") or []
            if len(pair) == 2:
                ha, hb = int(pair[0]), int(pair[1])
                key = (ha, hb) if ha < hb else (hb, ha)
                self._synergy_weight[key] = max(self._synergy_weight.get(key, 0.0), float(item.get("weight", 0.0)))

        self._side_synergies: list[tuple[tuple[int, int, float], ...]] = []
        self._side_anti_synergies: list[tuple[tuple[int, int, float, float, frozenset[int]], ...]] = []
        for s in (0, 1):
            h_to_slot = {self.ids[sl]: sl for sl in self.box[s] if self.ids[sl] < 900000}
            s_syns: list[tuple[int, int, float]] = []
            for (ha, hb), w_syn in self._synergy_weight.items():
                if ha in h_to_slot and hb in h_to_slot and w_syn > 0.0:
                    s_syns.append((h_to_slot[ha], h_to_slot[hb], w_syn))
            self._side_synergies.append(tuple(s_syns))

            s_antis: list[tuple[int, int, float, float, frozenset[int]]] = []
            for item in pack.anti_synergy_pairs:
                pair = item.get("pair") or []
                if len(pair) != 2:
                    continue
                ha, hb = int(pair[0]), int(pair[1])
                if ha in h_to_slot and hb in h_to_slot:
                    r_slots = frozenset(h_to_slot[int(rh)] for rh in (item.get("rescue_heroes") or []) if int(rh) in h_to_slot)
                    s_antis.append(
                        (
                            h_to_slot[ha],
                            h_to_slot[hb],
                            float(item.get("penalty", -0.10)),
                            float(item.get("rescued_penalty", 0.0)),
                            r_slots,
                        )
                    )
            self._side_anti_synergies.append(tuple(s_antis))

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

    def has_policy_support(self, slot: int) -> bool:
        idx = self.index.get(slot)
        if idx is not None and self.data["tier_rank"][idx] > 0:
            return True
        return slot in self.proxies

    def _latent_step_scores(
        self,
        step_i: int,
        available_target: list[int],
        groups: list[list[int]],
    ) -> dict[int, float]:
        k = BP_RULES[step_i].action_code
        b_emb_k = self.board_emb[k]
        vecs = [self.step_latents[step_i]]
        idx_map = self.index
        proxies_map = self.proxies
        for g_idx, grp in enumerate(groups):
            emb_g = b_emb_k[g_idx]
            for slot in grp:
                if slot in proxies_map:
                    p_idxs, p_scale = proxies_map[slot]
                    w_p = p_scale / len(p_idxs)
                    for p in p_idxs:
                        vecs.append(tuple(v * w_p for v in emb_g[p]))
                else:
                    h_idx = idx_map[slot]
                    if h_idx is not None:
                        vecs.append(emb_g[h_idx])
        hidden = tuple(map(math.tanh, map(sum, zip(*vecs))))
        wo_k = self.w_out[k]
        bo_k = self.b_out[k]
        cw0, cw1, cw2 = self.cross_w[k]
        ids_map = self.ids
        opp_rem_ids = {ids_map[a] for a in groups[4]}
        opp_pick_ids = {ids_map[a] for a in groups[1]}
        opp_ban_ids = {ids_map[a] for a in groups[3]}
        scores: dict[int, float] = {}
        for a in available_target:
            hid = ids_map[a]
            if hid >= 900000:
                scores[a] = -10.0
                continue
            if a in proxies_map:
                p_idxs, p_scale = proxies_map[a]
                sc = (
                    sum(bo_k[p] + sum(map(mul, wo_k[p], hidden)) for p in p_idxs) / len(p_idxs)
                ) + math.log(p_scale)
            else:
                idx = idx_map[a]
                if idx is not None:
                    sc = bo_k[idx] + sum(map(mul, wo_k[idx], hidden))
                else:
                    sc = -0.65
            if hid in opp_rem_ids:
                sc += cw0
            if hid in opp_pick_ids:
                sc += cw1
            if hid in opp_ban_ids:
                sc += cw2
            scores[a] = sc
        return scores

    def _base_logits(self, node: BPState) -> dict[int, float]:
        """Pure base model logits (completely blind to user private tiers/variants)."""
        i = node.sequence - 1
        rule = BP_RULES[i]
        s = rule.target_side
        remaining: list[list[int]] = []
        chosen: list[list[int]] = []
        banned: list[list[int]] = []
        for team in (s, 1 - s):
            used = mask_of(node, team) | mask_of(node, team, False)
            remaining.append([a for a in self.box[team] if not used & (1 << (a % SLOT_STRIDE))])
            chosen.append(list(slots(mask_of(node, team), team)))
            banned.append(list(slots(mask_of(node, team, False), team)))
        return self._latent_step_scores(i, remaining[0], chosen + banned + [remaining[1]])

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

        pair_cuts: set[tuple[int, int]] = set()
        single_cuts: dict[int, float] = {}
        if rule.action_type == "Ban":
            avail_slots = tuple(sorted(base_logits))
            for flag_arr in (self._wp_tank, self._wp_healer, self._wp_builder):
                if any(flag_arr[m] for m in mates):
                    continue
                rem_p = tuple(a for a in avail_slots if flag_arr[a])
                if len(rem_p) == 1:
                    single_cuts[rem_p[0]] = single_cuts.get(rem_p[0], 0.0) + 0.22
                elif len(rem_p) == 2 and rule.target_count == 2:
                    pair_cuts.add(rem_p)

        mate_hids = tuple(self.ids[m] for m in mates)
        syn_w_map = self._synergy_weight
        scores: dict[int, float] = {}
        for a, p in base_logits.items():
            s = p + self.single[a] + sum(self.ally[a, b] for b in mates) + sum(self.counter[a, b] for b in enemies)
            ha = self.ids[a]
            if rule.action_type == "Ban":
                if a in single_cuts:
                    s += single_cuts[a]
                # Boost disrupting verified S+/S combos with the opponent's already-locked heroes.
                for hm in mate_hids:
                    ckey = (ha, hm) if ha < hm else (hm, ha)
                    cw = syn_w_map.get(ckey, 0.0)
                    if cw:
                        s += cw * 3.0
            if is_own_turn and rule.action_type == "Pick":
                tier = self.hero_tier[a]
                s += TIER_PICK_DELTA[tier]
                if self.variant_single_delta[a]:
                    s += 0.08 * math.tanh(self.variant_single_delta[a] / 0.25)
                for hm in mate_hids:
                    ckey = (ha, hm) if ha < hm else (hm, ha)
                    cw = syn_w_map.get(ckey, 0.0)
                    if cw:
                        s += cw * 2.0
                for tag in self.effective_tags[a]:
                    s += self.preset_tag_weights.get(tag, 0.0) * 0.22
            elif is_own_turn and rule.action_type == "Ban":
                if ha in self.must_ban_set:
                    s += MUST_BAN_THREAT_BOOST
            scores[a] = s

        def key(action):
            ids = action.slot_ids
            strength = sum(scores[a] for a in ids)
            if len(ids) == 2:
                strength += self.ally[ids]
                if ids in pair_cuts:
                    strength += 0.26
                if rule.action_type == "Ban":
                    h0, h1 = self.ids[ids[0]], self.ids[ids[1]]
                    ckey = (h0, h1) if h0 < h1 else (h1, h0)
                    cw = syn_w_map.get(ckey, 0.0)
                    if cw:
                        strength += cw * 1.5
            return -strength, ids

        return sorted(actions, key=key)

    def _structural_winplan_bonus(self, members: tuple[int, ...]) -> float:
        n = len(members)
        if n < 2:
            return 0.0
        wp_b = self._wp_builder
        wp_f = self._wp_finisher
        b_cnt = 0
        f_cnt = 0
        bf_both = 0
        for a in members:
            ib = wp_b[a]
            ifn = wp_f[a]
            b_cnt += ib
            f_cnt += ifn
            if ib and ifn:
                bf_both += 1
        bonus = 0.0
        if b_cnt >= 1 and f_cnt >= 1 and (b_cnt + f_cnt > 2 or bf_both == 0):
            bonus += 0.05
            if b_cnt >= 2 and f_cnt >= 2 and (b_cnt + f_cnt - bf_both) >= 3:
                bonus += 0.025
        if n == 5:
            h_cnt = sum(self._wp_healer[a] for a in members)
            t_cnt = sum(self._wp_tank[a] for a in members)
            r_cnt = sum(self._wp_rush[a] for a in members)
            if h_cnt == 0:
                bonus -= 0.06 if r_cnt >= 3 else 0.14
            if t_cnt == 0 and r_cnt < 2:
                bonus -= 0.05
            elif t_cnt >= 2:
                bonus -= 0.12
            if f_cnt == 0:
                bonus -= 0.10
        return bonus

    def _combo_matrix_bonus(self, members: tuple[int, ...]) -> float:
        if len(members) < 2:
            return 0.0
        side = members[0] // SLOT_STRIDE
        mset = set(members)
        syn_sum = 0.0
        for sa, sb, w_syn in self._side_synergies[side]:
            if sa in mset and sb in mset:
                syn_sum += w_syn
        if syn_sum > 0.32:
            syn_sum = 0.32

        anti_sum = 0.0
        for sa, sb, pen, r_pen, r_slots in self._side_anti_synergies[side]:
            if sa in mset and sb in mset:
                anti_sum += r_pen if (r_slots and not mset.isdisjoint(r_slots)) else pen
        if anti_sum < -0.45:
            anti_sum = -0.45
        return syn_sum + anti_sum

    def base_team(self, members: tuple[int, ...]) -> float:
        roles = 0
        for a in members:
            roles |= self.roles[a]
        return (
            sum(self.single[a] for a in members)
            + self.cover[roles]
            + sum(self.ally[p] for p in combinations(members, 2))
            + self._structural_winplan_bonus(members)
            + self._combo_matrix_bonus(members)
        )

    def _own_personal_delta(self, members: tuple[int, ...]) -> float:
        if not members:
            return 0.0
        delta = 0.0
        tag_counts: dict[str, int] = {}
        for a in members:
            delta += TIER_PICK_DELTA[self.hero_tier[a]]
            for tag in self.effective_tags[a]:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1

        # Preset tag weighting (softly capped to avoid mono-tag distortion).
        preset_delta = 0.0
        for tag, w in self.preset_tag_weights.items():
            cnt = tag_counts.get(tag, 0)
            if cnt:
                preset_delta += w * min(cnt, 2) * 0.22
        delta += max(-0.12, min(0.12, preset_delta))

        # Bounded gear & variant synergy: meaningful build tie-breaker without swamping core hero strength
        # or overwhelming fallback/low-star tier penalties when only a subset of heroes have gear configured.
        gear_delta = 0.0
        for a in members:
            raw_v = self.variant_single_delta[a]
            syn = self.variant_synergy[a]
            if syn:
                other_tags: set[str] = set()
                for b in members:
                    if b != a:
                        other_tags.update(self.effective_tags[b])
                for tk, tv in syn.items():
                    if tk in other_tags:
                        raw_v += tv
                # Special tactical check: reduced_burst variant without any burst/single_target teammate.
                if "reduced_burst" in self.effective_tags[a]:
                    if "burst" not in other_tags and "single_target" not in other_tags:
                        gear_delta -= 0.12
            if raw_v:
                gear_delta += 0.10 * math.tanh(raw_v / 0.35)
        delta += max(-0.28, min(0.28, gear_delta))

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
        delta += steady_factor * (safety_bits * 0.08 - (avg_complexity - 0.5) * 0.30)
        if tag_counts.get("high_variance", 0):
            delta -= steady_factor * 0.06 * min(tag_counts["high_variance"], 2)
        if tag_counts.get("stable_stat", 0):
            delta += steady_factor * 0.04 * min(tag_counts["stable_stat"], 2)

        # Lightweight map-type synergy for own key gear & enchantments.
        rush_gear_ids = {"tiara_wind", "dog_boots", "acc_boots", "enchant_breeze", "enchant_rough_sea"}
        poke_gear_ids = {"butterfly_range_staff", "weapon_range_staff", "enchant_clock", "enchant_magic"}
        if self.map_id_int in {11, 15, 16, 18}:
            rush_gear_hits = sum(1 for a in members if any(v in rush_gear_ids for v in self.hero_variants[a]))
            if rush_gear_hits:
                delta += 0.02 * min(rush_gear_hits, 2)
        elif self.map_id_int in {12, 13, 14, 17}:
            poke_gear_hits = sum(1 for a in members if any(v in poke_gear_ids for v in self.hero_variants[a]))
            if poke_gear_hits:
                delta += 0.02 * min(poke_gear_hits, 2)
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

        gear_cross = 0.0
        for a in own_team:
            cnt = self.variant_counter[a]
            if not cnt:
                continue
            raw_x = 0.0
            for tk, tv in cnt.items():
                if tk in enemy_tags:
                    raw_x += tv
            if raw_x:
                gear_cross += 0.06 * math.tanh(raw_x / 0.25)
        delta += max(-0.14, min(0.14, gear_cross))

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
        # Build proxy ban logits using the latent bottleneck network for that ban step.
        i = ban_seq - 1
        chosen_own = list(slots(mask_of(node, self.own_side), self.own_side))
        banned_own = list(slots(mask_of(node, self.own_side, False), self.own_side))
        chosen_en = list(slots(mask_of(node, 1 - self.own_side), 1 - self.own_side))
        banned_en = list(slots(mask_of(node, 1 - self.own_side, False), 1 - self.own_side))
        used_en = mask_of(node, 1 - self.own_side) | mask_of(node, 1 - self.own_side, False)
        rem_en = [a for a in self.box[1 - self.own_side] if not used_en & (1 << (a % SLOT_STRIDE))]
        scores = self._latent_step_scores(i, available_own, [chosen_own, chosen_en, banned_own, banned_en, rem_en])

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
