"""End-to-end tests for two-line joint-plan sign-off gating and epoch replay."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from metro_ops_rag.action_cite_synth import ProposedActionRequest
from metro_ops_rag.cli import assemble_metro_engine, preload_metro_epochs
from metro_ops_rag.core.metro_wal_db import iso_to_epoch_sec
from metro_ops_rag.line_scope_acl_gate import DispatcherBadge
from metro_ops_rag.metro_qa_journal import DispatchIncidentInput

JOINT_PLANS = ("EM-L1-CBTC", "EM-L2-VENT")
QUERY_UTC = "2026-07-10T14:00:00Z"

# Verbatim action text grounded in the in-force Line 1 (R2) and Line 2 (R2) bulletins.
LINE1_ACTION = (
    "区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后"
    "限速25km/h以RM模式运行至前方站清客。"
)
LINE2_ACTION = (
    "列车迫停隧道发生火警时，环调必须按乘客疏散逆风原则启动区间风机，迎面风速控制在2.0m/s以上。"
)


class TestJointPlanSignoff(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.eng = assemble_metro_engine(Path(self.tmpdir.name) / "joint.sqlite")
        preload_metro_epochs(self.eng)
        self.query_sec = iso_to_epoch_sec(QUERY_UTC)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _input(self, journal_uid: str, badge: DispatcherBadge, query_sec: int) -> DispatchIncidentInput:
        return DispatchIncidentInput(
            journal_uid=journal_uid,
            incident_thread="INC-JOINT-1",
            turn_seq=1,
            utterance="1号线与2号线换乘故障联合处置如何下发？",
            badge=badge,
            query_epoch_sec=query_sec,
            joint_plan_codes=JOINT_PLANS,
            proposed_actions=(
                ProposedActionRequest(item_idx=1, action_text=LINE1_ACTION),
                ProposedActionRequest(item_idx=2, action_text=LINE2_ACTION),
            ),
        )

    def test_both_lines_permanently_authorized_fully_signs_joint_order(self) -> None:
        badge = DispatcherBadge(
            dispatcher_badge="DISP-OCC-001",
            role_title="CHIEF_NETWORK_DISPATCHER",
            line_mask_int=0b011,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
        )
        rec = self.eng["journal"].dispatch_and_log(self._input("JRN-JOINT-OK", badge, self.query_sec))
        sheet = rec.order_sheet
        self.assertEqual(sheet["disposition_status"], "JOINT_FULLY_SIGNED")
        self.assertEqual(sheet["verified_count"], 2)
        self.assertEqual(sheet["gap_plan_codes"], [])
        self.assertEqual(
            sorted(sheet["signed_plan_codes"]), ["EM-L1-CBTC", "EM-L2-VENT"]
        )
        self.assertTrue(sheet["scope_verdict"]["fully_authorized"])

    def test_temporary_line_override_does_not_release_joint_order(self) -> None:
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_sec + 3600,
        )
        rec = self.eng["journal"].dispatch_and_log(self._input("JRN-JOINT-TEMP", badge, self.query_sec))
        sheet = rec.order_sheet
        # Own-line (Line 1) steps are complete and executable -> partial sign-off with gaps,
        # never a full joint release based on the temporary override.
        self.assertEqual(sheet["disposition_status"], "PARTIAL_SIGNED_WITH_GAPS")
        self.assertEqual(sheet["verified_count"], 1)
        self.assertEqual(sheet["signed_plan_codes"], ["EM-L1-CBTC"])
        self.assertEqual(sheet["gap_plan_codes"], ["EM-L2-VENT"])
        gap = sheet["scope_gaps"][0]
        self.assertEqual(gap["gap_code"], "JOINT_LINE_TEMPORARY_ONLY")
        self.assertTrue(gap["granted_via_temporary_override"])
        rejected_codes = {r["rejection_code"] for r in sheet["rejected_actions"]}
        self.assertIn("JOINT_LINE_TEMPORARY_ONLY", rejected_codes)
        # No unsigned/over-reach step may carry a citation tag.
        self.assertTrue(all(c["plan_code"] == "EM-L1-CBTC" for c in sheet["cited_actions"]))

    def test_no_authorized_executable_subset_blocks_entire_order(self) -> None:
        # Dispatcher permanently holds neither line; an expired temporary override cannot help.
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L10-912",
            role_title="LINE10",
            line_mask_int=16,
            allowed_depots=("DEPOT_SOUTH",),
            override_mask_int=0b011,
            override_until_epoch=self.query_sec - 10,
        )
        rec = self.eng["journal"].dispatch_and_log(self._input("JRN-JOINT-BLOCK", badge, self.query_sec))
        sheet = rec.order_sheet
        self.assertEqual(sheet["disposition_status"], "BLOCKED")
        self.assertEqual(sheet["verified_count"], 0)
        self.assertEqual(
            set(sheet["gap_plan_codes"]), {"EM-L1-CBTC", "EM-L2-VENT"}
        )

    def test_override_expiry_recomputes_candidates_and_partial_becomes_blocked(self) -> None:
        badge_temp = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_sec + 3600,
        )
        before = self.eng["journal"].dispatch_and_log(
            self._input("JRN-JOINT-EXPIRY", badge_temp, self.query_sec)
        )
        self.assertEqual(before.order_sheet["disposition_status"], "PARTIAL_SIGNED_WITH_GAPS")

        # Re-evaluate at a later epoch once the override has expired: the Line 2 candidate is
        # recomputed out of scope and the temporary-only gap downgrades to an expired mismatch.
        later = self.eng["journal"].dispatch_and_log(
            self._input("JRN-JOINT-EXPIRY-LATE", badge_temp, self.query_sec + 7200)
        )
        late_sheet = later.order_sheet
        self.assertEqual(late_sheet["scope_verdict"]["override_expired"], True)
        gap_codes = {g["gap_code"] for g in late_sheet["scope_gaps"]}
        self.assertIn("LINE_OVERRIDE_EXPIRED", gap_codes)
        # Own Line 1 authorization is permanent, so the executable own-line subset still signs.
        self.assertEqual(late_sheet["disposition_status"], "PARTIAL_SIGNED_WITH_GAPS")
        self.assertEqual(late_sheet["signed_plan_codes"], ["EM-L1-CBTC"])

    def test_replay_at_original_epoch_reproduces_temporary_scope(self) -> None:
        badge_temp = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_sec + 3600,
        )
        rec = self.eng["journal"].dispatch_and_log(
            self._input("JRN-JOINT-REPLAY", badge_temp, self.query_sec)
        )
        self.assertEqual(rec.order_sheet["disposition_status"], "PARTIAL_SIGNED_WITH_GAPS")

        # Default replay re-uses the original query epoch and the persisted full credential.
        comp = self.eng["journal"].replay_journal("JRN-JOINT-REPLAY")
        self.assertEqual(comp.replay_epoch_sec, self.query_sec)
        self.assertFalse(comp.epoch_drift)
        self.assertEqual(comp.prior_status, comp.current_status)
        self.assertEqual(comp.prior_verified_count, comp.current_verified_count)

        saved = self.eng["journal"].fetch_journal("JRN-JOINT-REPLAY")
        self.assertEqual(saved["payload"]["request"]["override_mask_int"], 0b010)
        self.assertEqual(
            saved["payload"]["request"]["override_until_epoch"], self.query_sec + 3600
        )

    def test_replay_after_override_expiry_detects_scope_drift(self) -> None:
        badge_temp = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1",
            line_mask_int=0b001,
            allowed_depots=("DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"),
            override_mask_int=0b010,
            override_until_epoch=self.query_sec + 3600,
        )
        self.eng["journal"].dispatch_and_log(
            self._input("JRN-JOINT-DRIFT", badge_temp, self.query_sec)
        )
        comp = self.eng["journal"].replay_journal(
            "JRN-JOINT-DRIFT", replay_epoch_sec=self.query_sec + 7200
        )
        # The permanent own-line subset keeps signing (same status/count), but the Line 2
        # authorization gap changes nature once the override expires, which must be flagged.
        self.assertTrue(comp.scope_drift)
        self.assertTrue(comp.epoch_drift)
        self.assertIn("JOINT_LINE_TEMPORARY_ONLY", comp.prior_scope_gap_codes)
        self.assertIn("LINE_OVERRIDE_EXPIRED", comp.current_scope_gap_codes)
        self.assertEqual(comp.prior_status, "PARTIAL_SIGNED_WITH_GAPS")
        self.assertEqual(comp.current_status, "PARTIAL_SIGNED_WITH_GAPS")
        # The expired-override Line 2 action is no longer retrievable and gets rejected.
        self.assertIn("CROSS_LINE_SCOPE_VIOLATION", comp.rejection_codes)


if __name__ == "__main__":
    unittest.main()
