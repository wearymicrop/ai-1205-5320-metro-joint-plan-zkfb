"""Unit tests for superseded_plan_ban subpackage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from metro_ops_rag.core.metro_wal_db import MetroWalLedger, iso_to_epoch_sec
from metro_ops_rag.drill_epoch_store import DrillEpochStoreService, PlaybookEpochSpec
from metro_ops_rag.superseded_plan_ban import BanRules, SupersededPlanBanService


class TestSupersededPlanBan(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ledger = MetroWalLedger(Path(self.tmpdir.name) / "ban.sqlite")
        self.epochs = DrillEpochStoreService(self.ledger)
        self.ban = SupersededPlanBanService(self.epochs)

        self.epochs.register_epoch(
            PlaybookEpochSpec(
                epoch_uid="EP-BAN-R1",
                plan_code="EM-VENT",
                revision_tag=1,
                supersedes_uid=None,
                validity_status="SUPERSEDED",
                valid_since_utc="2025-01-01T00:00:00Z",
                valid_until_utc="2026-03-01T00:00:00Z",
                line_mask_int=2,
                depot_codes=("DEPOT_EAST",),
                headline="Old Vent",
                raw_bulletin="[S1] 向车头方向送风排烟。",
            )
        )
        self.epochs.register_epoch(
            PlaybookEpochSpec(
                epoch_uid="EP-BAN-R2",
                plan_code="EM-VENT",
                revision_tag=2,
                supersedes_uid="EP-BAN-R1",
                validity_status="IN_FORCE",
                valid_since_utc="2026-03-01T00:00:00Z",
                valid_until_utc=None,
                line_mask_int=2,
                depot_codes=("DEPOT_EAST",),
                headline="New Vent",
                raw_bulletin="[S1] 按乘客疏散逆风原则启动区间风机。",
            )
        )
        self.epochs.register_epoch(
            PlaybookEpochSpec(
                epoch_uid="EP-REVOKED-1",
                plan_code="EM-OLD",
                revision_tag=1,
                supersedes_uid=None,
                validity_status="REVOKED",
                valid_since_utc="2024-01-01T00:00:00Z",
                valid_until_utc="2025-12-01T00:00:00Z",
                line_mask_int=2,
                depot_codes=("DEPOT_EAST",),
                headline="Revoked",
                raw_bulletin="[S1] 已撤销预案。",
            )
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_superseded_plan_banned_and_points_to_replacement(self) -> None:
        steps = self.ledger.query_all_steps()
        active, report = self.ban.filter_in_force_steps(steps, iso_to_epoch_sec("2026-07-01T00:00:00Z"))
        self.assertEqual([s["epoch_uid"] for s in active], ["EP-BAN-R2"])
        by_uid = {n.epoch_uid: n for n in report.banned_notices}
        self.assertEqual(by_uid["EP-BAN-R1"].replacement_epoch_uid, "EP-BAN-R2")
        self.assertIn("SUPERSEDED", by_uid["EP-BAN-R1"].ban_reason)

    def test_revoked_plan_banned_with_no_replacement(self) -> None:
        dec = self.ban.check_step_status("EP-REVOKED-1", "EP-REVOKED-1#S01", iso_to_epoch_sec("2026-07-01T00:00:00Z"))
        self.assertFalse(dec.allowed)
        self.assertIsNone(dec.replacement_epoch_uid)
        self.assertEqual(dec.ban_reason, "PLAN_BANNED:REVOKED")

    def test_in_force_plan_before_valid_since_blocked(self) -> None:
        dec = self.ban.check_step_status("EP-BAN-R2", "EP-BAN-R2#S01", iso_to_epoch_sec("2026-02-01T00:00:00Z"))
        self.assertFalse(dec.allowed)
        self.assertIn("EPOCH_INACTIVE", dec.ban_reason)

    def test_in_force_plan_inside_window_allowed(self) -> None:
        dec = self.ban.check_step_status("EP-BAN-R2", "EP-BAN-R2#S01", iso_to_epoch_sec("2026-07-01T00:00:00Z"))
        self.assertTrue(dec.allowed)
        self.assertEqual(dec.ban_reason, "IN_FORCE")

    def test_custom_ban_rules_disable_replacement_hint(self) -> None:
        strict_ban = SupersededPlanBanService(self.epochs, rules=BanRules(suggest_replacement=False))
        _, report = strict_ban.filter_in_force_steps(
            self.ledger.query_all_steps(), iso_to_epoch_sec("2026-07-01T00:00:00Z")
        )
        self.assertTrue(all(n.replacement_epoch_uid is None for n in report.banned_notices))

    def test_unknown_epoch_uid_returns_unknown_decision(self) -> None:
        dec = self.ban.check_step_status("EP-NONE", "S1", iso_to_epoch_sec("2026-07-01T00:00:00Z"))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.ban_reason, "UNKNOWN_EPOCH")

    def test_inspect_plan_bans_traces_replacement_hops(self) -> None:
        matrix = self.ban.inspect_plan_bans("EM-VENT", iso_to_epoch_sec("2026-07-01T00:00:00Z"))
        self.assertEqual(matrix.active_epoch_uid, "EP-BAN-R2")
        self.assertEqual(matrix.banned_epoch_uids, ("EP-BAN-R1",))
        self.assertEqual(matrix.hops[0].next_epoch_uid, "EP-BAN-R2")
        self.assertEqual(matrix.hops[0].terminal_active_uid, "EP-BAN-R2")


if __name__ == "__main__":
    unittest.main()
