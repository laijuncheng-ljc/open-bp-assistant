from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from open_bp.evaluator import PersonalizedEvaluator
from open_bp.knowledge import load_knowledge_pack, verify_pack_integrity
from open_bp.profile import HeroConfig, make_default_profile
from open_bp.server import create_server
from open_bp.state import SLOT_STRIDE


class TestGearEnchantAndExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def _build_ev(self, map_id: int, sample: dict, profile) -> tuple[PersonalizedEvaluator, tuple[int, ...], tuple[int, ...]]:
        entries = {}
        for side in (0, 1):
            for idx, hid in enumerate(sample["boxes"][side]):
                entries[side * SLOT_STRIDE + idx] = {"slot_id": side * SLOT_STRIDE + idx, "hero_id": hid}
        ev = PersonalizedEvaluator(entries, map_id, sample["side"], self.pack, profile)
        own_five = tuple(ev.box[sample["side"]][:5])
        enemy_five = tuple(ev.box[1 - sample["side"]][:5])
        return ev, own_five, enemy_five

    def test_pack_contains_11_enchants_and_passes_integrity(self) -> None:
        res = verify_pack_integrity(self.pack.pack_dir)
        self.assertTrue(res["ok"])
        enchants = [v for v in self.pack.variants if v.get("category") == "enchant"]
        self.assertEqual(len(enchants), 11)
        for v in self.pack.variants:
            self.assertTrue(bool(v.get("short_label")), f"Missing short_label for {v.get('variant_id')}")
            if v.get("category") == "enchant":
                self.assertEqual(v.get("exclusive_group"), "enchant_key")
        for vid in (
            "enchant_breeze", "enchant_full_moon", "enchant_clock", "enchant_rough_sea",
            "enchant_magic", "enchant_thorns", "enchant_steel", "enchant_hard_rock",
            "enchant_tree", "enchant_crystal", "enchant_ice",
            "tiara_wind", "head_anti_aoe", "weapon_range_staff", "weapon_burst_breaker",
            "acc_boots", "perfume_utility", "anti_silence_accessory", "acc_burst_emblem", "acc_survival_guard",
        ):
            self.assertIn(vid, self.pack.variants_by_id)

    def test_map_and_tolerance_gear_enchant_scoring_and_antisymmetry(self) -> None:
        sample = self.pack.sample_draft(0)
        own_box = list(sample["boxes"][sample["side"]])

        p_rush = make_default_profile(self.pack)
        p_rush.own_box = list(own_box)
        p_rush.tolerance = 0.88
        p_rush.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        p_rush.heroes[str(own_box[0])].variants = ["tiara_wind", "enchant_breeze", "acc_boots"]
        p_rush.heroes[str(own_box[1])].variants = ["enchant_rough_sea"]

        p_poke = make_default_profile(self.pack)
        p_poke.own_box = list(own_box)
        p_poke.tolerance = 0.88
        p_poke.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        p_poke.heroes[str(own_box[0])].variants = ["weapon_range_staff", "enchant_clock"]
        p_poke.heroes[str(own_box[1])].variants = ["enchant_magic"]

        # On rush map (11), rush gear gets map bonus while poke gear does not.
        ev_rush_m11, own_five, enemy_five = self._build_ev(11, sample, p_rush)
        ev_poke_m11, _, _ = self._build_ev(11, sample, p_poke)
        self.assertAlmostEqual(ev_rush_m11.compare(own_five, enemy_five), -ev_rush_m11.compare(enemy_five, own_five), places=10)
        diff_rush_map = ev_rush_m11.compare(own_five, enemy_five) - ev_poke_m11.compare(own_five, enemy_five)

        # On choke/poke map (13), poke gear gets map bonus while rush gear does not.
        ev_rush_m13, _, _ = self._build_ev(13, sample, p_rush)
        ev_poke_m13, _, _ = self._build_ev(13, sample, p_poke)
        self.assertAlmostEqual(ev_poke_m13.compare(own_five, enemy_five), -ev_poke_m13.compare(enemy_five, own_five), places=10)
        diff_poke_map = ev_poke_m13.compare(own_five, enemy_five) - ev_rush_m13.compare(own_five, enemy_five)

        self.assertGreater(diff_rush_map + diff_poke_map, 0.0)

        # Steady (basic, low tolerance) must favor stable_stat over high_variance relative to ceiling (advanced, high tolerance).
        p_steady_gear = make_default_profile(self.pack)
        p_steady_gear.own_box = list(own_box)
        p_steady_gear.heroes = {str(h): HeroConfig(tier="playable", star=6, variants=["enchant_steel"]) for h in own_box}
        p_var_gear = make_default_profile(self.pack)
        p_var_gear.own_box = list(own_box)
        p_var_gear.heroes = {str(h): HeroConfig(tier="playable", star=6, variants=["enchant_breeze"]) for h in own_box}

        p_steady_gear.tolerance = 0.12
        p_var_gear.tolerance = 0.12
        ev_s_low, own_f, en_f = self._build_ev(11, sample, p_steady_gear)
        ev_v_low, _, _ = self._build_ev(11, sample, p_var_gear)
        gap_low = ev_s_low.compare(own_f, en_f) - ev_v_low.compare(own_f, en_f)

        p_steady_gear.tolerance = 0.88
        p_var_gear.tolerance = 0.88
        ev_s_high, _, _ = self._build_ev(11, sample, p_steady_gear)
        ev_v_high, _, _ = self._build_ev(11, sample, p_var_gear)
        gap_high = ev_s_high.compare(own_f, en_f) - ev_v_high.compare(own_f, en_f)

        self.assertGreater(gap_low, gap_high)

    def test_http_export_import_and_auto_gear_keep_secrets_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server, ctx = create_server(host="127.0.0.1", port=0, data_dir=tmp)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def req(path: str, method: str = "GET", body: dict | None = None):
                    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
                    headers = {"Content-Type": "application/json"} if data is not None else {}
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                    with urllib.request.urlopen(r, timeout=10) as resp:
                        return resp.read().decode("utf-8"), dict(resp.headers.items())

                boot_txt, _ = req("/api/bootstrap")
                prof = json.loads(boot_txt)["profile"]
                own = list(prof["own_box"])
                secret_key = "sk-never-export-this-secret-88888"

                # Set API key + customize hero 0, clear variants on others so auto-gear only fills empty heroes.
                prof["llm_settings"] = {
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-4o-mini",
                    "api_key": secret_key,
                }
                for i, hid in enumerate(own):
                    prof["heroes"][str(hid)] = {
                        "tier": "core" if i == 0 else "playable",
                        "star": 6,
                        "variants": ["enchant_thorns", "acc_survival_guard"] if i == 0 else [],
                        "note": "主力反伤" if i == 0 else "",
                    }
                req("/api/profile", "POST", {"profile": prof, "reason": "setup"})

                # 1. Auto-gear fills empty heroes WITHOUT overwriting hero 0.
                ag_txt, _ = req("/api/profile/auto-gear", "POST", {"overwrite": False})
                ag = json.loads(ag_txt)
                self.assertTrue(ag["ok"])
                self.assertEqual(ag["filled_count"], len(own) - 1)
                self.assertEqual(ag["profile"]["heroes"][str(own[0])]["variants"], ["enchant_thorns", "acc_survival_guard"])

                # 2. Export produces readable portable JSON with zero API key / llm_settings leakage.
                exp_txt, exp_hdrs = req("/api/profile/export")
                self.assertIn("attachment", exp_hdrs.get("Content-Disposition", ""))
                self.assertNotIn(secret_key, exp_txt)
                self.assertNotIn("llm_settings", exp_txt)
                exp = json.loads(exp_txt)
                self.assertEqual(exp["export_format"], "open-bp-box-v1")
                self.assertEqual(exp["heroes"][str(own[0])]["tier_label"], "偏好")
                self.assertIn("荆棘", "".join(exp["heroes"][str(own[0])]["variant_labels"]))

                # 3. Modify box locally, then import exported JSON -> restores box & gear while preserving local secret!
                modified = dict(ag["profile"])
                modified["own_box"] = own[:5]
                modified["preset"] = "fast_rush"
                req("/api/profile", "POST", {"profile": modified, "reason": "mutate"})

                imp_txt, _ = req("/api/profile/import", "POST", {"data": exp})
                imp = json.loads(imp_txt)
                self.assertTrue(imp["ok"])
                self.assertEqual(len(imp["profile"]["own_box"]), len(own))
                self.assertEqual(imp["profile"]["heroes"][str(own[0])]["variants"], ["enchant_thorns", "acc_survival_guard"])
                self.assertTrue(imp["profile"]["llm_settings"]["has_api_key"])
                self.assertEqual(ctx.store.load().llm_settings["api_key"], secret_key)
                self.assertTrue(any("import" in s["id"] for s in imp["snapshots"]))
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
