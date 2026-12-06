"""Service facade for metro dispatch journaling and epoch-drift replay."""

from __future__ import annotations

from typing import Any

from ..action_cite_synth.service import ActionCiteSynthService
from ..core.metro_wal_db import MetroWalLedger
from ..drill_epoch_store.service import DrillEpochStoreService
from ..incident_turn_parse.service import IncidentTurnParseService
from ..line_scope_acl_gate.service import LineScopeAclGateService
from ..playbook_dual_fetch.service import PlaybookDualFetchService
from .contracts import (
    DispatchIncidentInput,
    DispatchJournalRecord,
    EpochReplayComparison,
)
from .journal_auditor import compare_journal_at_epoch, run_dispatch_workflow


class MetroQaJournalService:
    """Coordinates full metro emergency dispatch grounding and WAL journaling."""

    def __init__(
        self,
        ledger: MetroWalLedger,
        parser_svc: IncidentTurnParseService,
        acl_svc: LineScopeAclGateService,
        epoch_svc: DrillEpochStoreService,
        fetch_svc: PlaybookDualFetchService,
        synth_svc: ActionCiteSynthService,
    ) -> None:
        self.ledger = ledger
        self.parser_svc = parser_svc
        self.acl_svc = acl_svc
        self.epoch_svc = epoch_svc
        self.fetch_svc = fetch_svc
        self.synth_svc = synth_svc

    def dispatch_and_log(self, item: DispatchIncidentInput) -> DispatchJournalRecord:
        return run_dispatch_workflow(
            item=item,
            ledger=self.ledger,
            parser_svc=self.parser_svc,
            acl_svc=self.acl_svc,
            epoch_svc=self.epoch_svc,
            fetch_svc=self.fetch_svc,
            synth_svc=self.synth_svc,
            persist_wal=True,
        )

    def replay_journal(
        self,
        journal_uid: str,
        replay_epoch_sec: int | None = None,
    ) -> EpochReplayComparison:
        return compare_journal_at_epoch(
            journal_uid=journal_uid,
            replay_epoch_sec=replay_epoch_sec,
            ledger=self.ledger,
            parser_svc=self.parser_svc,
            acl_svc=self.acl_svc,
            epoch_svc=self.epoch_svc,
            fetch_svc=self.fetch_svc,
            synth_svc=self.synth_svc,
        )

    def fetch_journal(self, journal_uid: str) -> dict[str, Any] | None:
        return self.ledger.load_dispatch_journal(journal_uid)

    def recent_checkpoints(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.ledger.list_checkpoints(limit=limit)
