import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))

import prod_gate


SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


class ProdReleaseRules(unittest.TestCase):
    def test_main_tip_without_test_success_is_refused(self):
        with self.assertRaises(prod_gate.ProdGateError):
            prod_gate.promotion_decision("", SHA_B, True, {SHA_A}, SHA_A)

    def test_commit_outside_main_is_refused(self):
        with self.assertRaises(prod_gate.ProdGateError):
            prod_gate.promotion_decision(SHA_C, SHA_B, False, {SHA_C}, None)

    def test_verified_commit_can_be_promoted(self):
        self.assertEqual(
            prod_gate.promotion_decision(SHA_A, SHA_B, True, {SHA_A}, None),
            SHA_A,
        )

    def test_same_prod_commit_is_not_published_again(self):
        self.assertIsNone(prod_gate.promotion_decision("", SHA_A, True, {SHA_A}, SHA_A))

    def test_short_sha_is_rejected(self):
        with self.assertRaises(prod_gate.ProdGateError):
            prod_gate.normalize_sha("abc")

    def test_compare_status(self):
        self.assertTrue(prod_gate.main_contains_sha("identical"))
        self.assertTrue(prod_gate.main_contains_sha("ahead"))
        self.assertFalse(prod_gate.main_contains_sha("behind"))
        self.assertFalse(prod_gate.main_contains_sha("diverged"))

    def test_inactive_after_success_stays_verified_and_failure_does_not(self):
        deployments = [
            {"id": 1, "sha": SHA_A, "created_at": "2026-11-23T10:00:00Z"},
            {"id": 2, "sha": SHA_B, "created_at": "2026-11-23T11:00:00Z"},
        ]
        statuses = {
            1: [
                {"id": 1, "state": "success", "created_at": "2026-11-23T10:01:00Z"},
                {"id": 2, "state": "inactive", "created_at": "2026-11-23T11:02:00Z"},
            ],
            2: [
                {"id": 3, "state": "success", "created_at": "2026-11-23T11:01:00Z"},
                {"id": 4, "state": "failure", "created_at": "2026-11-23T11:03:00Z"},
            ],
        }
        self.assertEqual(prod_gate.verified_test_shas(deployments, statuses), {SHA_A})
        self.assertIsNone(prod_gate.current_prod_sha(deployments, statuses))

    def test_current_prod_is_the_newest_success(self):
        deployments = [
            {"id": 1, "sha": SHA_A, "created_at": "2026-11-23T10:00:00Z"},
            {"id": 2, "sha": SHA_B, "created_at": "2026-11-23T12:00:00Z"},
        ]
        statuses = {
            1: [{"id": 1, "state": "inactive", "created_at": "2026-11-23T12:02:00Z"},
                {"id": 2, "state": "success", "created_at": "2026-11-23T10:01:00Z"}],
            2: [{"id": 3, "state": "success", "created_at": "2026-11-23T12:01:00Z"}],
        }
        self.assertEqual(prod_gate.verified_test_shas(deployments, statuses), {SHA_A, SHA_B})
        self.assertEqual(prod_gate.current_prod_sha(deployments, statuses), SHA_B)


if __name__ == "__main__":
    unittest.main()
