from __future__ import annotations

import unittest

from open_bp.evaluator import PersonalizedEvaluator
from open_bp.knowledge import default_pack_dir, load_knowledge_pack, verify_pack_integrity
from open_bp.profile import make_default_profile
from open_bp.skeleton import analyze_skeletons
from open_bp.state import BPState, SLOT_STRIDE


class TestKnowledgeAndSkeleton(unittest.TestCase):
    def test_pack_integrity(self) -> None:
        res = verify_pack_integrity(default_pack_dir())
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(len(res["verified_files"]), 5)

    def test_pack_integrity_tolerates_json_crlf_and_rejects_tampering(self) -> None:
        import shutil
        import tempfile
        from pathlib import Path

        src = default_pack_dir()
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "knowledge_pack"
            shutil.copytree(src, dst)
            for p in dst.glob("*.json"):
                raw = p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                p.write_bytes(raw)
            res = verify_pack_integrity(dst)
            self.assertTrue(res["ok"])

            tampered = dst / "variants.json"
            text = tampered.read_text(encoding="utf-8")
            tampered.write_text(text.replace("清风", "微风", 1), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_pack_integrity(dst)

    def test_graybox_risks_and_skeleton_alerts(self) -> None:
        pack = load_knowledge_pack(verify_hashes=True)
        sample = pack.sample_draft(1)  # Has 37 and 99261 on both boxes
        profile = make_default_profile(pack)
        entries = {}
        for side in (0, 1):
            for idx, hid in enumerate(sample["boxes"][side]):
                entries[side * SLOT_STRIDE + idx] = {"slot_id": side * SLOT_STRIDE + idx, "hero_id": hid}
        ev = PersonalizedEvaluator(entries, sample["map"], sample["side"], pack, profile)

        warnings = ev.enemy_graybox_warnings(set(sample["boxes"][1 - sample["side"]]))
        titles = [w["title"] for w in warnings]
        self.assertTrue(any("穿鞋" in t for t in titles))
        self.assertTrue(any("异材" in t for t in titles))

        own_five = tuple(ev.box[sample["side"]][:5])
        alerts, tip = analyze_skeletons(BPState(sequence=1), own_five, ev, pack)
        self.assertIsInstance(alerts, list)
        self.assertTrue(bool(tip))


if __name__ == "__main__":
    unittest.main()
