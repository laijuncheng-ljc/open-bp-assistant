from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from open_bp.evaluator import PersonalizedEvaluator
from open_bp.knowledge import load_knowledge_pack
from open_bp.profile import HeroConfig, make_default_profile
from open_bp.server import resolve_default_data_dir
from open_bp.solver import solve, solve_dual_modes
from open_bp.state import SLOT_STRIDE


class TestV112BpQualityAndPersistence(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def _build_ev(self, box0: list[int], box1: list[int], map_id: int, own_side: int, profile) -> PersonalizedEvaluator:
        entries = {}
        for side, box in ((0, box0), (1, box1)):
            for idx, hid in enumerate(box):
                entries[side * SLOT_STRIDE + idx] = {"slot_id": side * SLOT_STRIDE + idx, "hero_id": hid}
        return PersonalizedEvaluator(entries, map_id, own_side, self.pack, profile)

    def test_persistent_user_data_and_non_destructive_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_localapp = root / "LocalAppData"
            old_release_dir = root / "Downloads" / "OpenBPAssistant"
            old_ud = old_release_dir / "user_data"
            (old_ud / "cv_templates").mkdir(parents=True, exist_ok=True)
            (old_ud / "snapshots").mkdir(parents=True, exist_ok=True)
            (old_ud / "user_profile.json").write_text(
                json.dumps({"profile_name": "老用户配置", "own_box": [37, 99290]}, ensure_ascii=False),
                encoding="utf-8",
            )
            (old_ud / "cv_layout.json").write_text(json.dumps({"left": [0.1, 0.2]}), encoding="utf-8")
            (old_ud / "cv_templates" / "99273_skin1.png").write_bytes(b"\x89PNG\r\n\x1a\nOLD")
            (old_ud / "snapshots" / "snap1.json").write_text("{}", encoding="utf-8")

            new_release_exe = root / "Downloads" / "OpenBPAssistant-v1.1.2" / "OpenBPAssistant.exe"
            new_release_exe.parent.mkdir(parents=True, exist_ok=True)
            new_release_exe.write_bytes(b"")

            env_patch = {"LOCALAPPDATA": str(fake_localapp), "OPEN_BP_USER_DATA_DIR": ""}
            with patch.dict(os.environ, env_patch, clear=False):
                resolved = resolve_default_data_dir(
                    self.pack.pack_dir,
                    frozen=True,
                    executable_path=new_release_exe,
                )
            self.assertEqual(resolved, (fake_localapp / "OpenBPAssistant" / "user_data").resolve())
            self.assertTrue((resolved / "user_profile.json").is_file())
            self.assertEqual(json.loads((resolved / "user_profile.json").read_text("utf-8"))["profile_name"], "老用户配置")
            self.assertTrue((resolved / "cv_layout.json").is_file())
            self.assertEqual((resolved / "cv_templates" / "99273_skin1.png").read_bytes(), b"\x89PNG\r\n\x1a\nOLD")
            self.assertTrue((resolved / "snapshots" / "snap1.json").is_file())

            # Updating persistent profile must NEVER be overwritten by a subsequent upgrade launch.
            (resolved / "user_profile.json").write_text(
                json.dumps({"profile_name": "新版已修改配置", "own_box": [37, 99290, 99272]}, ensure_ascii=False),
                encoding="utf-8",
            )
            newer_exe = root / "Desktop" / "OpenBPAssistant-v1.2.0" / "OpenBPAssistant.exe"
            newer_exe.parent.mkdir(parents=True, exist_ok=True)
            newer_exe.write_bytes(b"")
            with patch.dict(os.environ, env_patch, clear=False):
                resolved2 = resolve_default_data_dir(
                    self.pack.pack_dir,
                    frozen=True,
                    executable_path=newer_exe,
                )
            self.assertEqual(resolved2, resolved)
            self.assertEqual(json.loads((resolved2 / "user_profile.json").read_text("utf-8"))["profile_name"], "新版已修改配置")

            # Portable opt-in via portable.flag keeps data beside the exe.
            (newer_exe.parent / "portable.flag").write_text("", encoding="utf-8")
            with patch.dict(os.environ, env_patch, clear=False):
                portable_dir = resolve_default_data_dir(
                    self.pack.pack_dir,
                    frozen=True,
                    executable_path=newer_exe,
                )
            self.assertEqual(portable_dir, (newer_exe.parent / "user_data").resolve())

    def test_verified_combos_anti_synergies_and_bounded_gear(self) -> None:
        self.assertGreaterEqual(len(self.pack.synergy_pairs), 20)
        self.assertGreaterEqual(len(self.pack.anti_synergy_pairs), 10)

        box0 = [99290, 99287, 99261, 29, 99285, 99237, 99283, 99293, 99264, 99281, 99292, 37, 99291, 99273, 99272]
        box1 = [99290, 99261, 99287, 99293, 99285, 99242, 99264, 99237, 99283, 99292, 99291, 99281, 37, 99296, 99272]
        profile = make_default_profile(self.pack)
        profile.own_box = list(box1)
        profile.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in box1}
        # Replicate sparse gear setup on only 3 heroes + 4-star fallback 伦伯特.
        profile.heroes["37"].variants = ["dog_perfume", "tiara_wind"]
        profile.heroes["99285"].variants = ["perfume_utility", "tiara_wind"]
        profile.heroes["99287"].variants = ["perfume_utility", "tiara_wind"]
        profile.heroes["99296"].tier = "fallback"
        profile.heroes["99296"].star = 4

        ev = self._build_ev(box0, box1, 14, 1, profile)
        s0 = {ev.ids[sl]: sl for sl in ev.box[0]}
        s1 = {ev.ids[sl]: sl for sl in ev.box[1]}

        # 1. Strict antisymmetry preserved with combos + anti-synergies + bounded gear.
        t_own = tuple(sorted(s1[h] for h in [99283, 37, 99292, 99272, 99264]))
        t_opp = tuple(sorted(s0[h] for h in [99292, 99290, 37, 99237, 99272]))
        self.assertAlmostEqual(ev.base_compare(t_own, t_opp), -ev.base_compare(t_opp, t_own), places=12)
        self.assertAlmostEqual(ev.compare(t_own, t_opp), -ev.compare(t_opp, t_own), places=12)

        # 2. Sparse gear on 2 heroes must NEVER inflate _own_personal_delta above +0.45 (previously +1.49!).
        t_geared = tuple(sorted(s1[h] for h in [99281, 37, 99292, 99285, 99242]))
        self.assertLess(ev._own_personal_delta(t_geared), 0.45)
        self.assertLess(ev._cross_personal_delta(t_geared, t_opp), 0.16)

        # 3. Anti-synergy (古巨拉+蝴姆巴巴) penalized vs 穆宁 at step 17.
        t_bfly = tuple(sorted(s1[h] for h in [99283, 37, 99292, 99261, 99264]))
        self.assertGreater(ev.compare(t_own, t_opp), ev.compare(t_bfly, t_opp))

        # 4. True healer bit must NOT flag 阿云(99283) / 修罗(99285) / 恩雅(99237) as healers.
        self.assertEqual(ev._wp_healer[s1[99283]], 0)
        self.assertEqual(ev._wp_healer[s1[99285]], 0)
        self.assertEqual(ev._wp_healer[s1[99237]], 0)
        self.assertEqual(ev._wp_healer[s1[99292]], 1)
        self.assertEqual(ev._wp_healer[s1[99293]], 1)

    def test_no_garbage_ban_exploit_and_monotonic_scenario_scores(self) -> None:
        box0 = [99290, 99287, 99261, 29, 99285, 99237, 99283, 99293, 99264, 99281, 99292, 37, 99291, 99273, 99272]
        box1 = [99290, 99261, 99287, 99293, 99285, 99242, 99264, 99237, 99283, 99292, 99291, 99281, 37, 99296, 99272]
        profile = make_default_profile(self.pack)
        profile.own_box = list(box1)
        profile.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in box1}
        profile.heroes["37"].variants = ["dog_perfume", "tiara_wind"]
        profile.heroes["99285"].variants = ["perfume_utility", "tiara_wind"]
        profile.heroes["99287"].variants = ["perfume_utility", "tiara_wind"]
        profile.heroes["99296"].tier = "fallback"
        profile.heroes["99296"].star = 4

        steps_full = [
            [99287], [99287], [99292],
            [29, 99283], [99283], [99285, 99291], [99290],
            [99261, 99293], [37], [99281, 99290], [37],
            [99281, 99291], [99292], [99293, 99237], [99237],
            [99273, 99285], [99261], [99296, 99272], [99272], [99242],
        ]

        # Step #04 Ban(2): must NOT recommend low-threat garbage ban 辉黯(99264)/初真(99273) while 秘法 is open.
        st4 = {"map": 14, "side": 1, "boxes": [box0, box1], "steps": steps_full[:3]}
        res4 = solve(st4, self.pack, profile)
        ban4 = set(res4["current"]["heroes"])
        self.assertNotIn(99264, ban4)
        self.assertNotIn(99273, ban4)
        self.assertIn(99290, ban4)
        # Returned scenarios must be monotonically non-increasing in score.
        scores4 = [sc["score_personalized"] for sc in res4["scenarios"]]
        self.assertEqual(scores4, sorted(scores4, reverse=True))

        # Step #08 Ban(2): must NEVER recommend banning 辉黯(99264), and must be monotonically sorted.
        st8 = {"map": 14, "side": 1, "boxes": [box0, box1], "steps": steps_full[:7]}
        res8 = solve(st8, self.pack, profile)
        ban8 = set(res8["current"]["heroes"])
        self.assertNotIn(99264, ban8)
        scores8 = [sc["score_personalized"] for sc in res8["scenarios"]]
        self.assertEqual(scores8, sorted(scores8, reverse=True))

        # Step #17 Pick(1): must recommend 穆宁(99272), NOT anti-synergy 蝴姆巴巴(99261).
        st17 = {"map": 14, "side": 1, "boxes": [box0, box1], "steps": steps_full[:16]}
        dual17 = solve_dual_modes(st17, self.pack, profile)
        self.assertEqual(dual17["basic"]["current"]["heroes"], [99272])
        self.assertEqual(dual17["advanced"]["current"]["heroes"], [99272])


if __name__ == "__main__":
    unittest.main()
