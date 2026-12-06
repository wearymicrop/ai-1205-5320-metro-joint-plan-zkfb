"""Unit tests for line_scope_acl_gate subpackage (bitmask + depot & )."""

from __future__ import annotations

import unittest

from metro_ops_rag.line_scope_acl_gate import DispatcherBadge, LineScopeAclGateService


class TestLineScopeAclGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = LineScopeAclGateService()

    def test_encode_lines_builds_combined_bitmask(self) -> None:
        mask = self.gate.encode_lines(["LINE_01", "LINE_04"])
        self.assertEqual(mask, 0b00101)
        with self.assertRaises(ValueError):
            self.gate.encode_lines(["LINE_99"])

    def test_line_bitmask_blocks_other_line(self) -> None:
        badge = DispatcherBadge("DISP-L1", "L1", line_mask_int=1, allowed_depots=("DEPOT_WEST", "OCC_CENTRAL"))
        ok = self.gate.check_plan_scope(badge, 1, "DEPOT_WEST,OCC_CENTRAL", 1780000000)
        bad = self.gate.check_plan_scope(badge, 4, "DEPOT_NORTH,OCC_CENTRAL", 1780000000)
        self.assertTrue(ok.permitted)
        self.assertFalse(bad.permitted)
        self.assertEqual(bad.reason, "LINE_MASK_MISMATCH")

    def test_depot_intersection_required_even_when_line_matches(self) -> None:
        badge = DispatcherBadge("DISP-L10", "DEPOT_ONLY", line_mask_int=16, allowed_depots=("DEPOT_SOUTH",))
        outcome = self.gate.check_plan_scope(badge, 16, "DEPOT_NORTH,OCC_CENTRAL", 1780000000)
        self.assertFalse(outcome.permitted)
        self.assertEqual(outcome.reason, "DEPOT_SCOPE_MISMATCH")

    def test_temporary_line_override_respects_expiry_epoch(self) -> None:
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1",
            role_title="RELIEF",
            line_mask_int=1,
            allowed_depots=("DEPOT_WEST", "DEPOT_NORTH", "OCC_CENTRAL"),
            override_mask_int=4,
            override_until_epoch=1780001000,
        )
        before = self.gate.check_plan_scope(badge, 4, "DEPOT_NORTH", 1780000500)
        after = self.gate.check_plan_scope(badge, 4, "DEPOT_NORTH", 1780001000)
        self.assertTrue(before.permitted)
        self.assertFalse(after.permitted)
        self.assertEqual(after.reason, "LINE_OVERRIDE_EXPIRED")

    def test_prefilter_gate_blocks_out_of_scope_before_ranking(self) -> None:
        # Unauthorized line steps must be gated out prior to BM25/semantic scoring.
        badge = DispatcherBadge("DISP-L4", "L4", line_mask_int=4, allowed_depots=("DEPOT_NORTH", "OCC_CENTRAL"))
        candidates = [
            {"epoch_uid": "EP-L1", "line_mask_int": 1, "depot_codes_csv": "DEPOT_WEST,OCC_CENTRAL"},
            {"epoch_uid": "EP-L4", "line_mask_int": 4, "depot_codes_csv": "DEPOT_NORTH,OCC_CENTRAL"},
            {"epoch_uid": "EP-L4-DEPOT", "line_mask_int": 4, "depot_codes_csv": "DEPOT_SOUTH"},
        ]
        passed, report = self.gate.gate_steps(badge, candidates, 1780000000)
        self.assertEqual([c["epoch_uid"] for c in passed], ["EP-L4"])
        self.assertEqual(report.blocked_epochs["EP-L1"], "LINE_MASK_MISMATCH")
        self.assertEqual(report.blocked_epochs["EP-L4-DEPOT"], "DEPOT_SCOPE_MISMATCH")

    def test_non_positive_mask_rejected(self) -> None:
        bad_badge = DispatcherBadge("DISP-0", "NONE", line_mask_int=0, allowed_depots=("OCC_CENTRAL",))
        with self.assertRaises(ValueError):
            self.gate.compile_token(bad_badge, 1780000000)


if __name__ == "__main__":
    unittest.main()
