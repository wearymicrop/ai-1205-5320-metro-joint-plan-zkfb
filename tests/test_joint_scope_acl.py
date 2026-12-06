"""Unit tests for joint two-line plan authorization scoping in line_scope_acl_gate."""

from __future__ import annotations

import unittest

from metro_ops_rag.line_scope_acl_gate import (
    DispatcherBadge,
    LineScopeAclGateService,
    PlanScopeRequirement,
)


class TestJointScopeAuthorization(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = LineScopeAclGateService()
        # Joint plan spans Line 1 (bit 1) and Line 2 (bit 2), each with its own depot.
        self.requirements = (
            PlanScopeRequirement(
                plan_code="EM-L1-CBTC",
                plan_line_mask=0b001,
                plan_depots=("DEPOT_WEST", "OCC_CENTRAL"),
                line_bit_name="LINE_01",
            ),
            PlanScopeRequirement(
                plan_code="EM-L2-VENT",
                plan_line_mask=0b010,
                plan_depots=("DEPOT_EAST", "OCC_CENTRAL"),
                line_bit_name="LINE_02",
            ),
        )
        self.query_epoch = 1780000000

    def test_full_permanent_authorization_signs_whole_joint_plan(self) -> None:
        badge = DispatcherBadge(
            dispatcher_badge="DISP-OCC-001",
            role_title="CHIEF",
            line_mask_int=0b011,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
        )
        verdict = self.gate.evaluate_joint_scope(badge, self.requirements, self.query_epoch)
        self.assertTrue(verdict.fully_authorized)
        self.assertEqual(
            set(verdict.granted_plan_codes), {"EM-L1-CBTC", "EM-L2-VENT"}
        )
        self.assertEqual(verdict.gap_plan_codes, ())
        self.assertEqual(verdict.permanent_line_mask, 0b011)

    def test_single_line_temporary_override_must_not_release_joint_signoff(self) -> None:
        # Permanent credential only covers Line 1; Line 2 is reachable solely via a
        # temporary override that is still valid at the query epoch.
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_epoch + 1000,
        )
        verdict = self.gate.evaluate_joint_scope(badge, self.requirements, self.query_epoch)
        self.assertFalse(verdict.fully_authorized)
        # The effective mask still reaches Line 2 for retrieval/candidate computation.
        self.assertEqual(verdict.effective_line_mask, 0b011)
        self.assertEqual(verdict.granted_plan_codes, ("EM-L1-CBTC",))
        self.assertEqual(verdict.gap_plan_codes, ("EM-L2-VENT",))
        gap = verdict.plan_gaps[0]
        self.assertEqual(gap.gap_code, "JOINT_LINE_TEMPORARY_ONLY")
        self.assertTrue(gap.granted_via_temporary_override)

    def test_expired_override_recomputes_to_line_mask_mismatch(self) -> None:
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_epoch - 1,
        )
        verdict = self.gate.evaluate_joint_scope(badge, self.requirements, self.query_epoch)
        self.assertFalse(verdict.fully_authorized)
        self.assertTrue(verdict.override_expired)
        # Half-open expiry boundary: at/after override_until_epoch the bit is dropped.
        self.assertEqual(verdict.effective_line_mask, 0b001)
        self.assertEqual(verdict.plan_gaps[0].gap_code, "LINE_OVERRIDE_EXPIRED")

    def test_depot_gap_reported_even_when_line_bit_overlaps(self) -> None:
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b011,
            allowed_depots=("DEPOT_WEST",),  # no DEPOT_EAST / OCC_CENTRAL for Line 2 plan
        )
        verdict = self.gate.evaluate_joint_scope(badge, self.requirements, self.query_epoch)
        self.assertFalse(verdict.fully_authorized)
        gap = next(g for g in verdict.plan_gaps if g.plan_code == "EM-L2-VENT")
        self.assertEqual(gap.gap_code, "DEPOT_SCOPE_MISMATCH")
        self.assertEqual(gap.matched_depots, ())

    def test_requirements_collapsed_one_per_plan_from_rows(self) -> None:
        rows = [
            {
                "plan_code": "EM-L1-CBTC",
                "line_mask_int": 0b001,
                "depot_codes_csv": "DEPOT_WEST,OCC_CENTRAL",
            },
            {
                "plan_code": "EM-L1-CBTC",
                "line_mask_int": 0b001,
                "depot_codes_csv": "OCC_CENTRAL",
            },
            {
                "plan_code": "EM-L2-VENT",
                "line_mask_int": 0b010,
                "depot_codes_csv": "DEPOT_EAST",
            },
        ]
        requirements = self.gate.build_requirements(rows)
        self.assertEqual([r.plan_code for r in requirements], ["EM-L1-CBTC", "EM-L2-VENT"])
        l1 = requirements[0]
        self.assertEqual(l1.plan_depots, ("DEPOT_WEST", "OCC_CENTRAL"))
        self.assertEqual(l1.plan_line_mask, 0b001)

    def test_verdict_dict_is_json_serializable(self) -> None:
        import json

        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_epoch + 1000,
        )
        verdict = self.gate.evaluate_joint_scope(badge, self.requirements, self.query_epoch)
        encoded = json.dumps(verdict.as_dict(), ensure_ascii=False)
        decoded = json.loads(encoded)
        self.assertFalse(decoded["fully_authorized"])
        self.assertEqual(decoded["gap_plan_codes"], ["EM-L2-VENT"])


if __name__ == "__main__":
    unittest.main()
