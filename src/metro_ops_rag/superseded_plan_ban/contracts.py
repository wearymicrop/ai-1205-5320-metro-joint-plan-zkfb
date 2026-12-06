"""Public contracts for superseded and out-of-epoch emergency plan banning."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BanRules:
    """Rules controlling which playbook lifecycle statuses are banned."""

    banned_statuses: tuple[str, ...] = ("SUPERSEDED", "REVOKED", "DRAFT")
    suggest_replacement: bool = True


@dataclass(frozen=True)
class BannedPlanNotice:
    """Structured notice emitted when a superseded or revoked bulletin is filtered out."""

    epoch_uid: str
    plan_code: str
    validity_status: str
    ban_reason: str
    replacement_epoch_uid: str | None
    query_epoch_sec: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "epoch_uid": self.epoch_uid,
            "plan_code": self.plan_code,
            "validity_status": self.validity_status,
            "ban_reason": self.ban_reason,
            "replacement_epoch_uid": self.replacement_epoch_uid,
            "query_epoch_sec": self.query_epoch_sec,
        }


@dataclass(frozen=True)
class BanDecision:
    """Single-epoch ban check result."""

    epoch_uid: str
    step_uid: str
    allowed: bool
    ban_reason: str
    replacement_epoch_uid: str | None = None


@dataclass(frozen=True)
class BanReport:
    """Aggregate report of banned playbook epochs vs operational in-force steps."""

    query_epoch_sec: int
    examined_steps: int
    in_force_steps: int
    banned_notices: tuple[BannedPlanNotice, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "query_epoch_sec": self.query_epoch_sec,
            "examined_steps": self.examined_steps,
            "in_force_steps": self.in_force_steps,
            "banned_notices": [n.as_dict() for n in self.banned_notices],
        }


@dataclass(frozen=True)
class ReplacementHop:
    """Directed link tracing a superseded playbook to its active successor."""

    source_epoch_uid: str
    next_epoch_uid: str | None
    source_status: str
    terminal_active_uid: str | None


@dataclass(frozen=True)
class PlanBanMatrix:
    """Per-plan audit matrix showing active vs banned epochs and replacement hops."""

    plan_code: str
    query_epoch_sec: int
    active_epoch_uid: str | None
    banned_epoch_uids: tuple[str, ...]
    hops: tuple[ReplacementHop, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "plan_code": self.plan_code,
            "query_epoch_sec": self.query_epoch_sec,
            "active_epoch_uid": self.active_epoch_uid,
            "banned_epoch_uids": list(self.banned_epoch_uids),
            "hops": [
                {
                    "source_epoch_uid": h.source_epoch_uid,
                    "next_epoch_uid": h.next_epoch_uid,
                    "source_status": h.source_status,
                    "terminal_active_uid": h.terminal_active_uid,
                }
                for h in self.hops
            ],
        }
