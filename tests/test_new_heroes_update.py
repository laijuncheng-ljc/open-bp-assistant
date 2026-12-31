from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request

from open_bp.evaluator import PersonalizedEvaluator
from open_bp.knowledge import load_knowledge_pack
from open_bp.profile import HeroConfig, OverlayRule, make_default_profile, suggest_default_variants_for_hero
from open_bp.server import create_server, default_portraits_dir
from open_bp.solver import solve_dual_modes
from open_bp.state import BPState, SLOT_STRIDE
from open_bp.vision import VISION_AVAILABLE, TemplateLibrary, _detect_map_by_title_ocr


class TestNewHeroesAndMainlineBpUpgrades(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def _build_ev(
        self,
        box0: list[int],
        box1: list[int],
        map_id: int,
        own_side: int,
        profile,
    ) -> PersonalizedEvaluator:
        entries = {}
        for side, box in ((0, box0), (1, box1)):
            for idx, hid in enumerate(box):
                slot_id = side * SLOT_STRIDE + idx
                entries[slot_id] = {"slot_id": slot_id, "hero_id": hid}
        return PersonalizedEvaluator(entries, map_id, own_side, self.pack, profile)

    def test_new_heroes_and_map_in_pack_and_portraits(self) -> None:
        self.assertEqual(self.pack.hero_name(99296), "伦伯特")
        self.assertEqual(self.pack.hero_name(99297), "多娜")
        self.assertEqual(self.pack.map_name(19), "潮汐轨道")
        meta = self.pack.public_metadata()
        self.assertGreaterEqual(meta["hero_count"], 277)
        self.assertGreaterEqual(meta["map_count"], 13)

        active_w = self.pack.active_weight_heroes()
        active_lad = self.pack.active_ladder_heroes()
        for hid in (99296, 99297):
            self.assertIn(hid, active_w)
            self.assertIn(hid, active_lad)
            self.assertEqual(
                suggest_default_variants_for_hero(hid, self.pack),
                ["enchant_breeze", "acc_burst_emblem"],
            )

        if VISION_AVAILABLE:
            from PIL import Image, ImageDraw, ImageFont

            with tempfile.TemporaryDirectory() as tmp:
                lib = TemplateLibrary(tmp, builtin_dir=default_portraits_dir(self.pack.pack_dir))
                self.assertGreaterEqual(len(lib.list_hero_ids()), 277)
                for hid in (99296, 99297):
                    p = lib.resolve_portrait_path(hid)
                    self.assertIsNotNone(p)
                    with Image.open(p) as im:
                        self.assertEqual(im.size, (96, 96))
                        match = lib.match_crop(im, threshold=0.80)
                    self.assertTrue(match["matched"])
                    self.assertEqual(match["hero_id"], hid)
                    self.assertGreater(match["confidence"], 0.98)

            # Verify 4-char title OCR recognizes new map 19 "潮汐轨道"
            font_path = r"C:\Windows\Fonts\msyhbd.ttc"
            import os

            if os.path.isfile(font_path):
                canvas = Image.new("RGB", (960, 720), (24, 28, 34))
                dr = ImageDraw.Draw(canvas)
                dr.rectangle([int(960 * 0.37), int(720 * 0.57), int(960 * 0.63), int(720 * 0.61)], fill=(232, 224, 202))
                fnt = ImageFont.truetype(font_path, 20)
                bb = dr.textbbox((0, 0), "潮汐轨道", font=fnt)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                dr.text(((960 - tw) // 2 - bb[0], int(720 * 0.59) - th // 2 - bb[1]), "潮汐轨道", fill=(35, 28, 22), font=fnt)
                mid, conf = _detect_map_by_title_ocr(canvas, self.pack.catalog["maps"], x_axis=0.50)
                self.assertEqual(mid, 19)
                self.assertGreaterEqual(conf, 0.45)

    def test_cold_start_proxy_copick_floor_and_strict_antisymmetry(self) -> None:
        sample = self.pack.sample_draft(1)
        box0 = list(sample["boxes"][0][:12]) + [99295, 99296, 99297]
        box1 = list(sample["boxes"][1][:13]) + [99296, 99297]
        # Deduplicate while preserving 15 distinct heroes per side
        def _ensure_15(items: list[int], extras: list[int]) -> list[int]:
            out: list[int] = []
            for h in items + extras:
                if h not in out:
                    out.append(h)
                if len(out) == 15:
                    break
            return out

        box0 = _ensure_15([37, 99261, 99291, 99229, 99237, 99295, 99296, 99297], list(sample["boxes"][0]) + [100, 99290, 99287])
        box1 = _ensure_15([99296, 99297, 99293, 99294, 99285], list(sample["boxes"][1]) + [29, 122, 99272])

        profile = make_default_profile(self.pack)
        profile.own_box = list(box0)
        profile.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in box0}
        profile.heroes["99296"].tier = "core"
        profile.heroes["99297"].variants = ["enchant_breeze", "acc_burst_emblem"]
        profile.must_ban = [99297]
        profile.rules_overlay = [
            OverlayRule.from_dict(
                {
                    "id": "anti_new_rush",
                    "description": "应对新突进",
                    "when": {"enemy_has_heroes": [99296]},
                    "effect": {"delta": 0.35},
                }
            )
        ]

        ev = self._build_ev(box0, box1, 19, 0, profile)
        slot_of_0 = {ev.ids[a]: a for a in ev.box[0]}
        slot_of_1 = {ev.ids[a]: a for a in ev.box[1]}

        # 1. Cold-start proxies eliminate -0.08 single & flat -0.65 logit fallback without false tank/healer bits
        logits_step1 = ev.logits(BPState(sequence=1))
        logits_step3 = ev.logits(BPState(sequence=3))
        for hid in (99295, 99296, 99297):
            s0 = slot_of_0[hid]
            self.assertTrue(ev.has_policy_support(s0))
            self.assertGreater(ev.single[s0], 0.08, f"Expected positive proxied single for {hid}")
            self.assertNotAlmostEqual(logits_step1[s0], -0.65, places=3)
            self.assertNotAlmostEqual(logits_step3[s0], -0.65, places=3)
            self.assertNotAlmostEqual(logits_step1[s0], logits_step3[s0], places=3)
            self.assertEqual(ev.roles[s0] & 0b11, 0, f"{hid} must not inherit false tank/healer role bits")
            self.assertNotEqual(ev.roles[s0] & 16, 0, f"{hid} must carry single-target/burst/anti-guard bit")

        # 2. Dog + Sandra (37, 99291) and Celica + Enya (99229, 99237) negative co-pick noise clamped >= 0
        s_dog, s_sandra = slot_of_0[37], slot_of_0[99291]
        s_cel, s_enya = slot_of_0[99229], slot_of_0[99237]
        self.assertGreaterEqual(ev.ally[s_dog, s_sandra], 0.0)
        self.assertEqual(ev.ally[s_dog, s_sandra], ev.ally[s_sandra, s_dog])
        self.assertGreaterEqual(ev.ally[s_cel, s_enya], 0.0)
        self.assertEqual(ev.ally[s_cel, s_enya], ev.ally[s_enya, s_cel])

        # 3. Graybox warnings surface for 99296 & 99297
        warnings = ev.enemy_graybox_warnings({99296, 99297})
        warn_ids = {w["hero_id"] for w in warnings}
        self.assertIn(99296, warn_ids)
        self.assertIn(99297, warn_ids)

        # 4. Winplan distinct-body chain bonus & strict zero-sum antisymmetry across mixed trained+proxied teams
        # Single dual-tag hero alone with a pure tank must NOT self-trigger builder->finisher relay bonus
        s_tank = slot_of_0[37]
        s_fin = slot_of_0[99297]
        s_bld = slot_of_0[99237]
        self.assertEqual(ev._structural_winplan_bonus((s_tank, s_fin)), 0.0)
        self.assertGreaterEqual(ev._structural_winplan_bonus((s_bld, s_fin)), 0.05)

        own_five = (slot_of_0[37], slot_of_0[99261], slot_of_0[99237], slot_of_0[99296], slot_of_0[99297])
        enemy_five = (slot_of_1[99294], slot_of_1[99293], slot_of_1[99285], slot_of_1[99296], slot_of_1[99297])
        self.assertAlmostEqual(ev.base_compare(own_five, enemy_five), -ev.base_compare(enemy_five, own_five), places=12)
        self.assertAlmostEqual(ev.compare(own_five, enemy_five), -ev.compare(enemy_five, own_five), places=12)

        # 5. Full solve_dual_modes on map 19 with new heroes in both opening and endgame DP
        dual_open = solve_dual_modes(
            {"map": 19, "side": 0, "boxes": [box0, box1], "steps": [[], [box1[2]]]},
            self.pack,
            profile,
        )
        self.assertEqual(len(dual_open["basic"]["own"]), 5)
        self.assertEqual(len(dual_open["advanced"]["own"]), 5)
        # Mark 99296 as pure_bait and verify never picked
        profile.heroes["99296"].tier = "pure_bait"
        dual_bait = solve_dual_modes(
            {"map": 19, "side": 0, "boxes": [box0, box1], "steps": [[], [box1[2]]]},
            self.pack,
            profile,
        )
        self.assertNotIn(99296, dual_bait["basic"]["own"])
        self.assertNotIn(99296, dual_bait["advanced"]["own"])

    def test_http_bootstrap_and_portrait_endpoints_for_new_heroes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server, _ = create_server(host="127.0.0.1", port=0, data_dir=tmp)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{port}"
            try:
                with opener.open(f"{base}/api/bootstrap", timeout=10) as r:
                    boot = json.loads(r.read().decode("utf-8"))
                self.assertIn(99296, boot["weight_heroes"])
                self.assertIn(99297, boot["weight_heroes"])
                self.assertIn(99296, boot["ladder_heroes"])
                self.assertIn(99297, boot["ladder_heroes"])
                self.assertEqual(boot["catalog"]["maps"]["19"], "潮汐轨道")
                self.assertGreaterEqual(len(boot["vision"]["templates"]), 277)

                for hid in (99296, 99297):
                    with opener.open(f"{base}/api/vision/template/{hid}.png", timeout=10) as r:
                        raw = r.read()
                    self.assertEqual(r.status, 200)
                    self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
