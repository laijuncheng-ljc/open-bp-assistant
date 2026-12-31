from __future__ import annotations

import io
import tempfile
import unittest

from open_bp.knowledge import default_pack_dir
from open_bp.server import default_portraits_dir
from open_bp.vision import (
    VISION_AVAILABLE,
    RoiLayout,
    TemplateLibrary,
    detect_symmetric_landmarks,
    load_skin_feature_bank,
    recognize_image,
    render_annotated_preview_b64,
)


@unittest.skipUnless(VISION_AVAILABLE, "pillow/numpy not installed")
class TestVision(unittest.TestCase):
    def _make_synthetic_board(self, slot_colors: dict[tuple[int, int], tuple[int, int, int]]) -> bytes:
        from PIL import Image, ImageDraw

        w, h = 640, 360
        img = Image.new("RGB", (w, h), (20, 24, 30))
        draw = ImageDraw.Draw(img)
        layout = RoiLayout()
        for side, boxes in ((0, layout.side_0), (1, layout.side_1)):
            for idx, box in enumerate(boxes):
                x0, y0, x1, y1 = int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)
                color = slot_colors.get((side, idx), (60, 70, 85))
                draw.rectangle([x0, y0, x1, y1], fill=color)
                # Distinct diagonal/cross marker inside calibrated slots so gradients differ cleanly.
                if (side, idx) in slot_colors:
                    draw.ellipse([x0 + 4, y0 + 4, x1 - 4, y1 - 4], outline=(255, 255, 255), width=2)
                    if idx % 2 == 0:
                        draw.line([x0, y0, x1, y1], fill=(20, 20, 20), width=2)
                    else:
                        draw.line([x0, y1, x1, y0], fill=(240, 240, 120), width=2)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_calibrate_and_recognize_synthetic_slots(self) -> None:
        layout = RoiLayout()
        img_bytes = self._make_synthetic_board(
            {
                (0, 0): (210, 60, 60),
                (0, 1): (50, 180, 90),
                (1, 2): (60, 120, 230),
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            lib = TemplateLibrary(tmp)
            lib.calibrate_slot(img_bytes, layout, 0, 0, 37)
            lib.calibrate_slot(img_bytes, layout, 0, 1, 99261)
            lib.calibrate_slot(img_bytes, layout, 1, 2, 99287)

            res = recognize_image(img_bytes, layout, lib, threshold=0.80)
            self.assertEqual(res["template_count"], 3)
            self.assertEqual(res["sides"]["0"][0]["hero_id"], 37)
            self.assertEqual(res["sides"]["0"][1]["hero_id"], 99261)
            self.assertEqual(res["sides"]["1"][2]["hero_id"], 99287)
            self.assertGreater(res["sides"]["0"][0]["confidence"], 0.95)

            preview_b64 = render_annotated_preview_b64(img_bytes, layout, res)
            self.assertIsInstance(preview_b64, str)
            self.assertGreater(len(preview_b64), 100)
            self.assertIn("symmetry_audit", res)
            self.assertFalse(res["symmetry_audit"]["ok"])

    def test_detect_symmetric_landmarks_on_mirrored_bp_frame(self) -> None:
        from PIL import Image, ImageDraw

        w, h = 960, 720
        img = Image.new("RGB", (w, h), (22, 24, 28))
        dr = ImageDraw.Draw(img)
        # Symmetric top 'EMBATTLE' golden crest & timer bars around x_axis = 0.50
        for dx in (20, 55, 95, 130):
            dr.rectangle([w // 2 - dx - 8, 18, w // 2 - dx + 8, 48], fill=(220, 175, 75))
            dr.rectangle([w // 2 + dx - 8, 18, w // 2 + dx + 8, 48], fill=(220, 175, 75))
            dr.rectangle([w // 2 - dx - 6, 130, w // 2 - dx + 6, 185], fill=(205, 160, 65))
            dr.rectangle([w // 2 + dx - 6, 130, w // 2 + dx + 6, 185], fill=(205, 160, 65))
        # Left blue player banner & right red player banner
        dr.rectangle([int(0.06 * w), int(0.03 * h), int(0.18 * w), int(0.18 * h)], fill=(45, 95, 220))
        dr.rectangle([int(0.82 * w), int(0.03 * h), int(0.94 * w), int(0.18 * h)], fill=(215, 55, 55))
        # Paired '上阵英雄' golden column borders at 0.50 +/- 0.207, width 0.074, y in [0.32, 0.86]
        for cx in (0.50 - 0.207, 0.50 + 0.207):
            x0, x1 = int((cx - 0.037) * w), int((cx + 0.037) * w)
            y0, y1 = int(0.32 * h), int(0.86 * h)
            dr.rectangle([x0, y0, x1, y1], outline=(235, 185, 70), width=3)

        lm = detect_symmetric_landmarks(img)
        self.assertTrue(lm["ok"])
        self.assertAlmostEqual(lm["x_axis"], 0.50, delta=0.015)
        self.assertTrue(lm["player_banners_ok"])
        self.assertEqual(len(lm["side_0"]), 15)
        self.assertEqual(len(lm["side_1"]), 15)
        # Verify strict left-right mirror symmetry between Side 0 outer col (idx 0) and Side 1 outer col (idx 2)
        c0_outer = 0.5 * (lm["side_0"][0][0] + lm["side_0"][0][2])
        c1_outer = 0.5 * (lm["side_1"][2][0] + lm["side_1"][2][2])
        self.assertAlmostEqual((c0_outer + c1_outer) * 0.5, lm["x_axis"], delta=0.005)

    def test_builtin_skin_feature_bank_covers_sp_and_skins(self) -> None:
        pack_dir = default_pack_dir()
        bank_path = pack_dir / "skin_templates.dat"
        self.assertTrue(bank_path.is_file())
        hids, mat = load_skin_feature_bank(bank_path)
        self.assertGreaterEqual(len(hids), 500)
        self.assertEqual(mat.shape[0], len(hids))
        # Tiaris (29) SP + 7 skins and Rachel (56) SP + skins must all be present in the bank
        self.assertGreaterEqual(hids.count(29), 8)
        self.assertGreaterEqual(hids.count(56), 5)

        with tempfile.TemporaryDirectory() as tmp:
            lib = TemplateLibrary(
                tmp,
                builtin_dir=default_portraits_dir(pack_dir),
                skin_bank_path=bank_path,
            )
            self.assertGreaterEqual(len(lib.list_hero_ids()), 277)
            self.assertEqual(lib.skin_template_count, len(hids))
            mat_hids, full_mat = lib._matrix_bundle()
            self.assertEqual(len(mat_hids), len(lib.list_hero_ids()) + len(hids))
            self.assertEqual(full_mat.shape[0], len(mat_hids))


if __name__ == "__main__":
    unittest.main()
