from __future__ import annotations

import unittest

from open_bp.knowledge import load_knowledge_pack
from open_bp.profile import make_default_profile
from open_bp.rules import BP_RULES, phase_for_sequence
from open_bp.solver import solve, validate
from open_bp.state import SLOT_STRIDE, validate_action_history


class TestSolverCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def test_rules_length_and_phases(self) -> None:
        self.assertEqual(len(BP_RULES), 20)
        self.assertEqual(phase_for_sequence(1), "opening")
        self.assertEqual(phase_for_sequence(10), "middle")
        self.assertEqual(phase_for_sequence(15), "late")
        self.assertEqual(phase_for_sequence(20), "closing")

    def test_opening_and_ending_solve(self) -> None:
        profile = make_default_profile(self.pack)
        sample = self.pack.sample_draft(0)

        # Opening (step 3)
        st_open = {
            "map": sample["map"],
            "side": sample["side"],
            "boxes": sample["boxes"],
            "steps": sample["steps"][:2],
        }
        validate(st_open)
        out_open = solve(st_open, self.pack, profile)
        self.assertFalse(out_open["complete"])
        self.assertEqual(out_open["sequence"], 3)
        self.assertGreaterEqual(len(out_open["scenarios"]), 1)
        self.assertLessEqual(len(out_open["scenarios"]), 3)
        for sc in out_open["scenarios"]:
            self.assertEqual(len(sc["own"]), 5)
            self.assertEqual(len(sc["opponent"]), 5)
            self.assertTrue(sc["tactical_tip"])

        # Exact ending DP (step 12)
        st_end = {
            "map": sample["map"],
            "side": sample["side"],
            "boxes": sample["boxes"],
            "steps": sample["steps"][:11],
        }
        out_end = solve(st_end, self.pack, profile)
        self.assertEqual(out_end["sequence"], 12)
        self.assertGreaterEqual(len(out_end["scenarios"]), 1)

        # Complete draft (step 20 done)
        out_done = solve(sample, self.pack, profile)
        self.assertTrue(out_done["complete"])
        self.assertEqual(len(out_done["scenarios"]), 1)

    def test_skip_ban_accepted_empty_pick_rejected(self) -> None:
        sample = self.pack.sample_draft(0)
        rosters = {
            s: [{"slot_id": s * SLOT_STRIDE + i, "hero_id": h} for i, h in enumerate(sample["boxes"][s])]
            for s in (0, 1)
        }
        res_skip = validate_action_history(
            [{"sequence": 1, "side": 1, "action": "Ban", "slot_ids": []}],
            rosters,
        )
        self.assertTrue(res_skip.valid)
        self.assertEqual(res_skip.state.sequence, 2)

        res_bad_pick = validate_action_history(
            [
                {"sequence": 1, "side": 1, "action": "Ban", "slot_ids": [0]},
                {"sequence": 2, "side": 0, "action": "Ban", "slot_ids": [SLOT_STRIDE]},
                {"sequence": 3, "side": 0, "action": "Pick", "slot_ids": []},
            ],
            rosters,
        )
        self.assertFalse(res_bad_pick.valid)


if __name__ == "__main__":
    unittest.main()
