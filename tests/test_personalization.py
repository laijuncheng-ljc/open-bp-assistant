from __future__ import annotations

import math
import tempfile
import unittest

from open_bp.evaluator import PersonalizedEvaluator
from open_bp.knowledge import load_knowledge_pack
from open_bp.profile import TIER_LABELS, HeroConfig, OverlayRule, ProfileStore, make_default_profile
from open_bp.solver import solve, solve_dual_modes
from open_bp.state import BPState, SLOT_STRIDE


class TestPersonalization(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def _build_ev(self, sample: dict, profile) -> tuple[PersonalizedEvaluator, tuple[int, ...], tuple[int, ...]]:
        entries = {}
        for side in (0, 1):
            for idx, hid in enumerate(sample["boxes"][side]):
                entries[side * SLOT_STRIDE + idx] = {"slot_id": side * SLOT_STRIDE + idx, "hero_id": hid}
        ev = PersonalizedEvaluator(entries, sample["map"], sample["side"], self.pack, profile)
        own_five = tuple(side_slot for side_slot in ev.box[sample["side"]][:5])
        enemy_five = tuple(side_slot for side_slot in ev.box[1 - sample["side"]][:5])
        return ev, own_five, enemy_five

    def test_compare_strict_antisymmetry(self) -> None:
        sample = self.pack.sample_draft(0)
        profile = make_default_profile(self.pack)
        profile.must_ban = [sample["boxes"][1 - sample["side"]][0]]
        profile.rules_overlay = [
            OverlayRule.from_dict(
                {
                    "id": "r1",
                    "description": "test cross rule",
                    "when": {"enemy_has_heroes": [sample["boxes"][1 - sample["side"]][0]]},
                    "effect": {"delta": 0.9},
                }
            )
        ]
        ev, own_five, enemy_five = self._build_ev(sample, profile)
        self.assertAlmostEqual(ev.compare(own_five, enemy_five), -ev.compare(enemy_five, own_five), places=10)

    def test_dual_value_pure_bait_absorbs_ban_but_avoids_pick(self) -> None:
        sample = self.pack.sample_draft(0)
        own_side = sample["side"]
        own_box = sample["boxes"][own_side]
        # Pick the strongest hero in own box according to base model ban logits at step 1 (or 4).
        profile_base = make_default_profile(self.pack)
        profile_base.own_box = list(own_box)
        profile_base.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        ev_base, _, _ = self._build_ev(sample, profile_base)

        # Find highest-threat hero in own box using pure base logits at step 4 (double ban on side 0) or step 1.
        target_hero = own_box[0]
        profile_bait = make_default_profile(self.pack)
        profile_bait.own_box = list(own_box)
        profile_bait.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        profile_bait.heroes[str(target_hero)] = HeroConfig(tier="pure_bait", star=3, note="3星仅骗Ban")

        ev_bait, _, _ = self._build_ev(sample, profile_bait)
        st = BPState(sequence=1)
        # Opponent ban logits MUST be identical between playable and pure_bait!
        self.assertEqual(ev_base.logits(st), ev_bait.logits(st))

        # Telemetry must still report the bait hero.
        tele = ev_bait.bait_telemetry(st)
        self.assertEqual(len(tele), 1)
        self.assertEqual(tele[0]["hero_id"], target_hero)
        self.assertIsNotNone(tele[0]["rank"])

        # Solver on our OWN pick step (make target_hero available on step 3 by setting side=0 and skipping ban 1).
        st_pick = {
            "map": sample["map"],
            "side": 0,
            "boxes": [list(own_box), list(sample["boxes"][1 - own_side])],
            "steps": [[], [sample["boxes"][1 - own_side][0]]],
        }
        profile_bait_s0 = make_default_profile(self.pack)
        profile_bait_s0.own_box = list(own_box)
        profile_bait_s0.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        profile_bait_s0.heroes[str(target_hero)] = HeroConfig(tier="pure_bait", star=3)
        res = solve(st_pick, self.pack, profile_bait_s0)
        picked_rec = res["scenarios"][0]["current"]["heroes"]
        self.assertNotIn(target_hero, picked_rec)
        # Also shouldn't even appear in the projected own 5!
        self.assertNotIn(target_hero, res["scenarios"][0]["own"])

    def test_variant_modifiers_change_score(self) -> None:
        sample = self.pack.sample_draft(1)  # Contains both 37 (dog) and 99261 (butterfly)
        own_side = sample["side"]
        own_box = list(sample["boxes"][own_side])
        self.assertIn(37, own_box)
        self.assertIn(99261, own_box)

        p_boots = make_default_profile(self.pack)
        p_boots.own_box = own_box
        p_boots.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        p_boots.heroes["37"].variants = ["dog_boots"]
        p_boots.heroes["99261"].variants = ["butterfly_range_staff"]

        p_perfume = make_default_profile(self.pack)
        p_perfume.own_box = own_box
        p_perfume.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        p_perfume.heroes["37"].variants = ["dog_perfume"]
        p_perfume.heroes["99261"].variants = ["butterfly_burst"]

        # Ensure both 37 and 99261 are in the evaluated five.
        idx_dog = own_box.index(37)
        idx_bfly = own_box.index(99261)
        others = [i for i in range(len(own_box)) if i not in (idx_dog, idx_bfly)][:3]
        chosen_indices = sorted([idx_dog, idx_bfly] + others)
        own_slots = tuple(own_side * SLOT_STRIDE + i for i in chosen_indices)
        enemy_slots = tuple((1 - own_side) * SLOT_STRIDE + i for i in range(5))

        ev_boots, _, _ = self._build_ev(sample, p_boots)
        ev_perf, _, _ = self._build_ev(sample, p_perfume)
        s1 = ev_boots.compare(own_slots, enemy_slots)
        s2 = ev_perf.compare(own_slots, enemy_slots)
        self.assertFalse(math.isclose(s1, s2, abs_tol=1e-4))
        self.assertIn("reduced_burst", ev_boots.effective_tags[own_side * SLOT_STRIDE + idx_bfly])
        self.assertIn("burst", ev_perf.effective_tags[own_side * SLOT_STRIDE + idx_bfly])

    def test_tolerance_and_snapshot_rollback(self) -> None:
        sample = self.pack.sample_draft(0)
        p_low = make_default_profile(self.pack)
        p_low.tolerance = 0.0
        p_high = make_default_profile(self.pack)
        p_high.tolerance = 1.0
        ev_low, own_five, enemy_five = self._build_ev(sample, p_low)
        ev_high, _, _ = self._build_ev(sample, p_high)
        self.assertNotAlmostEqual(ev_low.compare(own_five, enemy_five), ev_high.compare(own_five, enemy_five), places=5)

        # Clamping overlay delta.
        rule = OverlayRule.from_dict({"id": "clamp", "description": "big", "when": {"enemy_has_tags": ["rush"]}, "effect": {"delta": 99.0}})
        self.assertEqual(rule.effect["delta"], 2.0)

        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(tmp, self.pack)
            p = store.load()
            orig_preset = p.preset
            p.preset = "fast_rush"
            snap_id = store.save(p, snapshot_reason="change")
            self.assertIsNotNone(snap_id)
            restored = store.rollback(snap_id)
            self.assertEqual(restored.preset, orig_preset)

    def test_four_preference_standards_and_dual_modes(self) -> None:
        self.assertEqual(TIER_LABELS["core"], "偏好")
        self.assertEqual(TIER_LABELS["playable"], "正常")
        self.assertEqual(TIER_LABELS["fallback"], "低练度")
        self.assertEqual(TIER_LABELS["pure_bait"], "绝不用(Ban)")

        # Verify Chinese & English aliases parse cleanly
        self.assertEqual(HeroConfig.from_dict({"tier": "偏好"}).tier, "core")
        self.assertEqual(HeroConfig.from_dict({"tier": "低练度"}).tier, "fallback")
        self.assertEqual(HeroConfig.from_dict({"tier": "绝不用(Ban)"}).tier, "pure_bait")

        sample = self.pack.sample_draft(0)
        own_box = list(sample["boxes"][0])
        enemy_box = list(sample["boxes"][1])
        profile = make_default_profile(self.pack)
        profile.own_box = list(own_box)
        profile.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        # Mark two heroes as '绝不用(Ban)' and verify neither basic nor advanced ever picks them
        banned_self_1, banned_self_2 = own_box[0], own_box[1]
        profile.heroes[str(banned_self_1)] = HeroConfig(tier="pure_bait", star=3)
        profile.heroes[str(banned_self_2)] = HeroConfig(tier="pure_bait", star=3)
        # Mark a playable hero as '偏好'
        fav_hero = own_box[4]
        profile.heroes[str(fav_hero)] = HeroConfig(tier="core", star=6)

        st_step3 = {"map": sample["map"], "side": 0, "boxes": [own_box, enemy_box], "steps": [[], [enemy_box[0]]]}
        dual = solve_dual_modes(st_step3, self.pack, profile)
        for mode in ("basic", "advanced"):
            pick_ids = (dual[mode]["own_pick"] or {}).get("heroes") or []
            team_ids = dual[mode]["own"]
            self.assertNotIn(banned_self_1, pick_ids)
            self.assertNotIn(banned_self_2, pick_ids)
            self.assertNotIn(banned_self_1, team_ids)
            self.assertNotIn(banned_self_2, team_ids)


if __name__ == "__main__":
    unittest.main()
