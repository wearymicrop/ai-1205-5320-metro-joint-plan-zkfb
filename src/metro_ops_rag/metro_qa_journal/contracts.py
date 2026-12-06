"""Public contracts for metro dispatch journals and epoch replay audits."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..action_cite_synth.contracts import ProposedActionRequest
from ..incident_turn_parse.contracts import ThreadUtterance
from ..line_scope_acl_gate.contracts import DispatcherBadge


@dataclass(frozen=True)
class DispatchIncidentInput:
    """End-to-end input for resolving an emergency dispatcher follow-up turn."""

    journal_uid: str
    incident_thread: str
    turn_seq: int
    utterance: str
    badge: DispatcherBadge
    query_epoch_sec: int
    proposed_actions: tuple[ProposedActionRequest, ...]
    prior_turns: tuple[ThreadUtterance, ...] = field(default_factory=tuple)
    limit: int = 5
    joint_plan_codes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DispatchJournalRecord:
    """Persisted emergency dispatch sheet with full citation provenance and checkpoint ID."""

    journal_uid: str
    incident_thread: str
    turn_seq: int
    dispatcher_badge: str
    query_epoch_sec: int
    authorized_line_mask: int
    expanded_query: str
    disposition_status: str
    checkpoint_id: int
    parse_detail: dict[str, Any]
    fetch_detail: dict[str, Any]
    order_sheet: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "journal_uid": self.journal_uid,
            "incident_thread": self.incident_thread,
            "turn_seq": self.turn_seq,
            "dispatcher_badge": self.dispatcher_badge,
            "query_epoch_sec": self.query_epoch_sec,
            "authorized_line_mask": self.authorized_line_mask,
            "expanded_query": self.expanded_query,
            "disposition_status": self.disposition_status,
            "checkpoint_id": self.checkpoint_id,
            "parse_detail": self.parse_detail,
            "fetch_detail": self.fetch_detail,
            "order_sheet": self.order_sheet,
        }


@dataclass(frozen=True)
class EpochReplayComparison:
    """Comparison between saved dispatch order and re-evaluation at a target epoch."""

    journal_uid: str
    prior_status: str
    current_status: str
    epoch_drift: bool
    prior_verified_count: int
    current_verified_count: int
    rejection_codes: tuple[str, ...]
    replay_epoch_sec: int
    prior_scope_gap_codes: tuple[str, ...] = field(default_factory=tuple)
    current_scope_gap_codes: tuple[str, ...] = field(default_factory=tuple)
    scope_drift: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "journal_uid": self.journal_uid,
            "prior_status": self.prior_status,
            "current_status": self.current_status,
            "epoch_drift": self.epoch_drift,
            "scope_drift": self.scope_drift,
            "prior_verified_count": self.prior_verified_count,
            "current_verified_count": self.current_verified_count,
            "rejection_codes": list(self.rejection_codes),
            "prior_scope_gap_codes": list(self.prior_scope_gap_codes),
            "current_scope_gap_codes": list(self.current_scope_gap_codes),
            "replay_epoch_sec": self.replay_epoch_sec,
        }
