"""Unit tests for action_cite_synth subpackage (zero-hallucination synthesis & )."""

from __future__ import annotations

import unittest

from metro_ops_rag.action_cite_synth import ActionCiteSynthService, ProposedActionRequest
from metro_ops_rag.playbook_dual_fetch.contracts import PlaybookFetchResult, RankedStepHit
from metro_ops_rag.superseded_plan_ban.contracts import BannedPlanNotice


class TestActionCiteSynth(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = ActionCiteSynthService(min_entailment=0.45, min_confidence=0.05)
        self.bulletin = "[S1] 区间列车车载ATP失联超过30秒时，限速25km/h以RM模式运行至前方站清客。\n[S2] 邻近折返站立即扣停后续上行客车并启用电话闭塞法。"
        s1 = "区间列车车载ATP失联超过30秒时，限速25km/h以RM模式运行至前方站清客。"
        s2 = "邻近折返站立即扣停后续上行客车并启用电话闭塞法。"
        p1 = self.bulletin.index(s1)
        p2 = self.bulletin.index(s2)
        self.fetch_res = PlaybookFetchResult(
            cache_digest="cd1",
            from_cache=False,
            scope_digest="sd1",
            manifest_digest="md1",
            params_digest="pd1",
            query_epoch_sec=1780000000,
            scoped_step_count=2,
            in_force_step_count=2,
            ranked_hits=(
                RankedStepHit(
                    step_uid="EP-L1-R2#S01",
                    epoch_uid="EP-L1-R2",
                    plan_code="EM-L1-CBTC",
                    step_ordinal=1,
                    line_mask_int=1,
                    depot_codes_csv="DEPOT_WEST,OCC_CENTRAL",
                    char_begin=p1,
                    char_finish=p1 + len(s1),
                    step_content=s1,
                    bm25_val=2.2,
                    semantic_cos=0.81,
                    rrf_fused=0.021,
                    prob_weight=0.58,
                ),
                RankedStepHit(
                    step_uid="EP-L1-R2#S02",
                    epoch_uid="EP-L1-R2",
                    plan_code="EM-L1-CBTC",
                    step_ordinal=2,
                    line_mask_int=1,
                    depot_codes_csv="DEPOT_WEST,OCC_CENTRAL",
                    char_begin=p2,
                    char_finish=p2 + len(s2),
                    step_content=s2,
                    bm25_val=1.9,
                    semantic_cos=0.72,
                    rrf_fused=0.018,
                    prob_weight=0.42,
                ),
            ),
            banned_notices=(
                BannedPlanNotice(
                    epoch_uid="EP-L1-R1",
                    plan_code="EM-L1-CBTC",
                    validity_status="SUPERSEDED",
                    ban_reason="PLAN_BANNED:SUPERSEDED",
                    replacement_epoch_uid="EP-L1-R2",
                    query_epoch_sec=1780000000,
                ),
            ),
        )

    def test_verified_actions_synthesize_with_citation_tags(self) -> None:
        sheet = self.svc.synthesize(
            requests=[
                ProposedActionRequest(1, "区间列车车载ATP失联超过30秒时，限速25km/h以RM模式运行至前方站清客。"),
                ProposedActionRequest(2, "邻近折返站立即扣停后续上行客车并启用电话闭塞法。"),
            ],
            fetch_result=self.fetch_res,
            authorized_line_mask=1,
            bulletins_by_epoch={"EP-L1-R2": self.bulletin},
        )
        self.assertEqual(sheet.disposition_status, "APPROVED_GROUNDED")
        self.assertEqual(sheet.verified_count, 2)
        self.assertEqual(sheet.cited_actions[0].citation_tag, "[EM-L1-CBTC#S01]")
        self.assertTrue(all(c.span_verified for c in sheet.cited_actions))

    def test_superseded_epoch_target_blocked(self) -> None:
        sheet = self.svc.synthesize(
            requests=[ProposedActionRequest(1, "允许直接转入NRM全速清客", target_epoch_uid="EP-L1-R1")],
            fetch_result=self.fetch_res,
            authorized_line_mask=1,
        )
        self.assertEqual(sheet.disposition_status, "BLOCKED")
        self.assertEqual(sheet.rejected_actions[0].rejection_code, "SUPERSEDED_PLAN_CITED")

    def test_unbacked_hallucinated_action_rejected(self) -> None:
        sheet = self.svc.synthesize(
            requests=[ProposedActionRequest(1, "关闭车站全部照明并要求乘客自行沿隧道步行离开")],
            fetch_result=self.fetch_res,
            authorized_line_mask=1,
        )
        self.assertEqual(sheet.disposition_status, "BLOCKED")
        self.assertEqual(sheet.rejected_actions[0].rejection_code, "UNBACKED_DISPATCH_ACTION")

    def test_cross_line_scope_violation_diagnosed(self) -> None:
        sheet = self.svc.synthesize(
            requests=[ProposedActionRequest(1, "站外积水漫过出入口防淹警戒线10cm时安装防汛挡水板")],
            fetch_result=self.fetch_res,
            authorized_line_mask=1,
            out_of_scope_steps=[
                {
                    "epoch_uid": "EP-L4-FLOOD",
                    "validity_status": "IN_FORCE",
                    "step_content": "站外积水漫过出入口防淹警戒线10cm时，值班站长立即安装组合式防汛挡水板。",
                }
            ],
        )
        self.assertEqual(sheet.rejected_actions[0].rejection_code, "CROSS_LINE_SCOPE_VIOLATION")

    def test_bulletin_span_drift_rejected(self) -> None:
        # Corrupted raw bulletin character offset must trigger BULLETIN_SPAN_DRIFT.
        corrupted = {"EP-L1-R2": "HEADER " + self.bulletin}
        sheet = self.svc.synthesize(
            requests=[ProposedActionRequest(1, "区间列车车载ATP失联超过30秒时，限速25km/h以RM模式运行至前方站清客。")],
            fetch_result=self.fetch_res,
            authorized_line_mask=1,
            bulletins_by_epoch=corrupted,
        )
        self.assertEqual(sheet.rejected_actions[0].rejection_code, "BULLETIN_SPAN_DRIFT")

    def test_empty_action_requests_rejected(self) -> None:
        sheet = self.svc.synthesize([], self.fetch_res, authorized_line_mask=1)
        self.assertEqual(sheet.disposition_status, "REJECTED_EMPTY_ACTIONS")
        self.assertEqual(sheet.rejected_actions[0].rejection_code, "NO_ACTIONS_SUBMITTED")


if __name__ == "__main__":
    unittest.main()
