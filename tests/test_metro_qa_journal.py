"""Unit tests for metro_qa_journal subpackage (WAL journaling & epoch replay)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from metro_ops_rag.action_cite_synth import ProposedActionRequest
from metro_ops_rag.cli import assemble_metro_engine, preload_metro_epochs
from metro_ops_rag.core.metro_wal_db import iso_to_epoch_sec
from metro_ops_rag.incident_turn_parse import ThreadUtterance
from metro_ops_rag.line_scope_acl_gate import DispatcherBadge
from metro_ops_rag.metro_qa_journal import DispatchIncidentInput


class TestMetroQaJournal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.eng = assemble_metro_engine(Path(self.tmpdir.name) / "journal.sqlite")
        preload_metro_epochs(self.eng)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_dispatch_and_log_persists_journal_and_checkpoint(self) -> None:
        badge = DispatcherBadge("DISP-L1-104", "L1", 1, ("DEPOT_WEST", "OCC_CENTRAL"))
        rec = self.eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-1",
                incident_thread="INC-1",
                turn_seq=1,
                utterance="1号线车次 T1042 车载ATP失联超过30秒如何限速运行？",
                badge=badge,
                query_epoch_sec=iso_to_epoch_sec("2026-07-10T10:00:00Z"),
                proposed_actions=(
                    ProposedActionRequest(
                        1, "区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后限速25km/h以RM模式运行至前方站清客。"
                    ),
                ),
            )
        )
        self.assertEqual(rec.disposition_status, "APPROVED_GROUNDED")
        self.assertGreater(rec.checkpoint_id, 0)
        loaded = self.eng["journal"].fetch_journal("JRN-1")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["disposition_status"], "APPROVED_GROUNDED")

    def test_replay_detects_epoch_drift_after_revocation(self) -> None:
        badge = DispatcherBadge("DISP-L1-104", "L1", 1, ("DEPOT_WEST", "OCC_CENTRAL"))
        self.eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-2",
                incident_thread="INC-2",
                turn_seq=1,
                utterance="1号线启用电话闭塞法扣停后续上行客车",
                badge=badge,
                query_epoch_sec=iso_to_epoch_sec("2026-07-10T10:00:00Z"),
                proposed_actions=(
                    ProposedActionRequest(1, "邻近折返站立即扣停后续上行客车并启用电话闭塞法。"),
                ),
            )
        )
        self.eng["epochs"].switch_epoch_status(
            "EP-L1-SIGNAL-R2",
            expected_cas_generation=1,
            target_status="REVOKED",
            valid_until_utc="2026-08-01T00:00:00Z",
        )
        comp = self.eng["journal"].replay_journal(
            "JRN-2", replay_epoch_sec=iso_to_epoch_sec("2026-08-02T00:00:00Z")
        )
        self.assertEqual(comp.prior_status, "APPROVED_GROUNDED")
        self.assertEqual(comp.current_status, "BLOCKED")
        self.assertTrue(comp.epoch_drift)
        self.assertIn("SUPERSEDED_PLAN_CITED", comp.rejection_codes)

    def test_multiturn_slot_carryover_logged_in_journal(self) -> None:
        badge = DispatcherBadge("DISP-L1-104", "L1", 1, ("DEPOT_WEST", "OCC_CENTRAL"))
        t1 = ThreadUtterance(1, "1号线车次 T1042 在 STA-XJ-03 发生 FLT-CBTC-11 失联。")
        rec = self.eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-3",
                incident_thread="INC-3",
                turn_seq=2,
                utterance="该车次何时能恢复CBTC？",
                badge=badge,
                query_epoch_sec=iso_to_epoch_sec("2026-07-10T10:05:00Z"),
                prior_turns=(t1,),
                proposed_actions=(
                    ProposedActionRequest(1, "轨旁ZC重启并完成位置初始化后，方可恢复CBTC连续控制。"),
                ),
            )
        )
        self.assertIn("T1042", rec.expanded_query)
        self.assertEqual(rec.disposition_status, "APPROVED_GROUNDED")

    def test_cross_line_dispatch_attempt_blocked_and_logged(self) -> None:
        l4_badge = DispatcherBadge("DISP-L4-408", "L4", 4, ("DEPOT_NORTH", "OCC_CENTRAL"))
        rec = self.eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-4",
                incident_thread="INC-4",
                turn_seq=1,
                utterance="1号线CBTC失联限速25km/h",
                badge=l4_badge,
                query_epoch_sec=iso_to_epoch_sec("2026-07-10T10:05:00Z"),
                proposed_actions=(
                    ProposedActionRequest(
                        1, "区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后限速25km/h以RM模式运行至前方站清客。"
                    ),
                ),
            )
        )
        self.assertEqual(rec.disposition_status, "BLOCKED")
        self.assertEqual(rec.order_sheet["rejected_actions"][0]["rejection_code"], "CROSS_LINE_SCOPE_VIOLATION")

    def test_recent_checkpoints_descending(self) -> None:
        ckpts = self.eng["journal"].recent_checkpoints(limit=10)
        self.assertGreater(len(ckpts), 0)
        ids = [c["ckpt_id"] for c in ckpts]
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_replay_unknown_journal_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.eng["journal"].replay_journal("JRN-MISSING")


if __name__ == "__main__":
    unittest.main()
