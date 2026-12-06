"""Unit tests for joint-plan order-level sign-off gating inside action_cite_synth."""

from __future__ import annotations

import unittest

from metro_ops_rag.action_cite_synth import ActionCiteSynthService, ProposedActionRequest
from metro_ops_rag.line_scope_acl_gate import DispatcherBadge, LineScopeAclGateService
from metro_ops_rag.playbook_dual_fetch.contracts import PlaybookFetchResult, RankedStepHit


def _hit(step_uid: str, plan_code: str, line_mask: int, content: str) -> RankedStepHit:
    return RankedStepHit(
        step_uid=step_uid,
        epoch_uid=f"{step_uid}#EP",
        plan_code=plan_code,
        step_ordinal=1,
        line_mask_int=line_mask,
        depot_codes_csv="OCC_CENTRAL",
        char_begin=0,
        char_finish=len(content),
        step_content=content,
        bm25_val=2.0,
        semantic_cos=0.8,
        rrf_fused=0.02,
        prob_weight=0.6,
    )


class TestSynthJointGate(unittest.TestCase):
    def setUp(self) -> None:
        self.synth = ActionCiteSynthService(min_entailment=0.45, min_confidence=0.05)
        self.acl = LineScopeAclGateService()
        self.l1_text = "一号线扣停后续列车并启用电话闭塞法。"
        self.l2_text = "二号线环调启动区间风机保持迎面风速。"
        self.fetch_res = PlaybookFetchResult(
            cache_digest="c",
            from_cache=False,
            scope_digest="s",
            manifest_digest="m",
            params_digest="p",
            query_epoch_sec=1000,
            scoped_step_count=2,
            in_force_step_count=2,
            ranked_hits=(
                _hit("L1#S01", "EM-L1-CBTC", 1, self.l1_text),
                _hit("L2#S01", "EM-L2-VENT", 2, self.l2_text),
            ),
        )
        self.requests = [
            ProposedActionRequest(1, self.l1_text),
            ProposedActionRequest(2, self.l2_text),
        ]
        self.requirements = self.acl.build_requirements(
            [
                {"plan_code": "EM-L1-CBTC", "line_mask_int": 1, "depot_codes_csv": "OCC_CENTRAL"},
                {"plan_code": "EM-L2-VENT", "line_mask_int": 2, "depot_codes_csv": "OCC_CENTRAL"},
            ]
        )

    def _verdict(self, badge: DispatcherBadge):
        return self.acl.evaluate_joint_scope(badge, self.requirements, 1000)

    def test_full_authorization_fully_signs_both_steps(self) -> None:
        badge = DispatcherBadge("D", "CHIEF", 0b011, ("OCC_CENTRAL",))
        sheet = self.synth.synthesize(
            self.requests, self.fetch_res, authorized_line_mask=0b011,
            joint_scope_verdict=self._verdict(badge),
        )
        self.assertEqual(sheet.disposition_status, "JOINT_FULLY_SIGNED")
        self.assertEqual(sheet.verified_count, 2)
        self.assertEqual(sheet.scope_gaps, ())

    def test_temporary_override_signs_only_own_line_with_gap(self) -> None:
        badge = DispatcherBadge(
            "D", "L1", 1, ("OCC_CENTRAL",),
            override_mask_int=2, override_until_epoch=2000,
        )
        sheet = self.synth.synthesize(
            self.requests, self.fetch_res, authorized_line_mask=0b011,
            joint_scope_verdict=self._verdict(badge),
        )
        self.assertEqual(sheet.disposition_status, "PARTIAL_SIGNED_WITH_GAPS")
        self.assertEqual(sheet.verified_count, 1)
        self.assertEqual(sheet.signed_plan_codes, ("EM-L1-CBTC",))
        self.assertEqual(sheet.gap_plan_codes, ("EM-L2-VENT",))
        # The temporarily-reachable step must not retain a citation tag.
        self.assertTrue(all(c.plan_code == "EM-L1-CBTC" for c in sheet.cited_actions))
        self.assertEqual(sheet.rejected_actions[0].rejection_code, "JOINT_LINE_TEMPORARY_ONLY")

    def test_no_authorized_subset_blocks_whole_order(self) -> None:
        badge = DispatcherBadge(
            "D", "L10", 16, ("OCC_CENTRAL",),
            override_mask_int=0b011, override_until_epoch=500,  # expired at epoch 1000
        )
        sheet = self.synth.synthesize(
            self.requests, self.fetch_res, authorized_line_mask=16,
            joint_scope_verdict=self._verdict(badge),
        )
        self.assertEqual(sheet.disposition_status, "BLOCKED")
        self.assertEqual(sheet.verified_count, 0)
        self.assertEqual(len(sheet.scope_gaps), 2)

    def test_single_plan_verdict_keeps_legacy_statuses(self) -> None:
        single_req = self.acl.build_requirements(
            [{"plan_code": "EM-L1-CBTC", "line_mask_int": 1, "depot_codes_csv": "OCC_CENTRAL"}]
        )
        badge = DispatcherBadge("D", "L1", 1, ("OCC_CENTRAL",))
        verdict = self.acl.evaluate_joint_scope(badge, single_req, 1000)
        sheet = self.synth.synthesize(
            [ProposedActionRequest(1, self.l1_text)],
            self.fetch_res,
            authorized_line_mask=1,
            joint_scope_verdict=verdict,
        )
        self.assertEqual(sheet.disposition_status, "APPROVED_GROUNDED")


if __name__ == "__main__":
    unittest.main()
