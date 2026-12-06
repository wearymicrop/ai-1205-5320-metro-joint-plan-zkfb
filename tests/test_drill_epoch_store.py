"""Unit tests for drill_epoch_store subpackage."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from metro_ops_rag.core.metro_wal_db import EpochCasConflictError, MetroWalLedger, iso_to_epoch_sec
from metro_ops_rag.drill_epoch_store import (
    DrillEpochStoreService,
    EpochWindowCollision,
    PlaybookEpochSpec,
)


class TestDrillEpochStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ledger = MetroWalLedger(Path(self.tmpdir.name) / "epochs.sqlite")
        self.svc = DrillEpochStoreService(self.ledger)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _epoch(
        self,
        uid: str,
        tag: int = 1,
        pred: str | None = None,
        status: str = "IN_FORCE",
        since: str = "2026-01-01T00:00:00Z",
        until: str | None = None,
        bulletin: str = "[S1] 限速25km/h运行。\n[S2] 启用电话闭塞法。",
    ) -> PlaybookEpochSpec:
        return PlaybookEpochSpec(
            epoch_uid=uid,
            plan_code="EM-L1-TEST",
            revision_tag=tag,
            supersedes_uid=pred,
            validity_status=status,
            valid_since_utc=since,
            valid_until_utc=until,
            line_mask_int=1,
            depot_codes=("DEPOT_WEST", "OCC_CENTRAL"),
            headline=f"Headline {uid}",
            raw_bulletin=bulletin,
        )

    def test_bulletin_steps_preserve_exact_raw_offsets(self) -> None:
        raw = "[S1] 限速２５ｋｍ／ｈ运行。\n[S2] 确认轨行区无对向列车。"
        res = self.svc.register_epoch(self._epoch("EP-1", bulletin=raw))
        self.assertEqual(res["steps_indexed"], 2)
        for st in self.ledger.query_all_steps():
            self.assertEqual(raw[st["char_begin"] : st["char_finish"]], st["step_content"])

    def test_colliding_drill_epochs_rejected(self) -> None:
        # Overlapping half-open [valid_since, valid_until) windows in same plan_code must fail.
        self.svc.register_epoch(
            self._epoch("EP-1", 1, None, "IN_FORCE", "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z")
        )
        with self.assertRaises(EpochWindowCollision):
            self.svc.register_epoch(
                self._epoch("EP-2", 2, "EP-1", "IN_FORCE", "2026-05-15T00:00:00Z", None)
            )

    def test_contiguous_half_open_epochs_succeed(self) -> None:
        self.svc.register_epoch(
            self._epoch("EP-1", 1, None, "SUPERSEDED", "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z")
        )
        res = self.svc.register_epoch(
            self._epoch("EP-2", 2, "EP-1", "IN_FORCE", "2026-06-01T00:00:00Z", None)
        )
        self.assertEqual(res["epoch_uid"], "EP-2")
        audit = self.svc.audit_plan("EM-L1-TEST")
        self.assertEqual(audit.colliding_pairs, ())
        self.assertFalse(audit.cyclic_links)

    def test_cas_generation_conflict_rejected(self) -> None:
        # Stale cas_generation cannot overwrite a concurrently transitioned epoch.
        self.svc.register_epoch(self._epoch("EP-1", 1, None, "DRAFT", "2026-01-01T00:00:00Z", None))
        after = self.svc.switch_epoch_status("EP-1", expected_cas_generation=1, target_status="IN_FORCE")
        self.assertEqual(after["cas_generation"], 2)
        with self.assertRaises(EpochCasConflictError):
            self.svc.switch_epoch_status("EP-1", expected_cas_generation=1, target_status="REVOKED")

    def test_point_in_time_half_open_boundary_check(self) -> None:
        self.svc.register_epoch(
            self._epoch("EP-1", 1, None, "IN_FORCE", "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
        )
        t_start = iso_to_epoch_sec("2026-02-01T00:00:00Z")
        t_end = iso_to_epoch_sec("2026-03-01T00:00:00Z")
        self.assertTrue(self.svc.check_at_epoch("EP-1", t_start).active_at_epoch)
        self.assertFalse(self.svc.check_at_epoch("EP-1", t_end).active_at_epoch)

    def test_missing_supersedes_uid_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.register_epoch(self._epoch("EP-2", 2, pred="EP-MISSING"))


if __name__ == "__main__":
    unittest.main()
