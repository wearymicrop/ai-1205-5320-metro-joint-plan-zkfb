"""Public contracts for metro emergency drill-epoch version chains."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class EpochWindowCollision(ValueError):
    """Raised when two non-draft playbook epochs overlap in [valid_since, valid_until)."""


@dataclass(frozen=True)
class PlaybookEpochSpec:
    """Registration payload for a metro emergency playbook epoch."""

    epoch_uid: str
    plan_code: str
    revision_tag: int
    supersedes_uid: str | None
    validity_status: str
    valid_since_utc: str
    valid_until_utc: str | None
    line_mask_int: int
    depot_codes: tuple[str, ...]
    headline: str
    raw_bulletin: str


@dataclass(frozen=True)
class ActionStepDraft:
    """Extracted action step with exact raw Unicode span and 64-dim projection."""

    step_uid: str
    epoch_uid: str
    step_ordinal: int
    char_begin: int
    char_finish: int
    step_content: str
    token_tf: dict[str, int]
    proj_vec: tuple[float, ...]


@dataclass(frozen=True)
class EpochPointCheck:
    """Point-in-time evaluation for an epoch at query_epoch_sec."""

    epoch_uid: str
    query_epoch_sec: int
    active_at_epoch: bool
    validity_status: str
    diagnostic_code: str


@dataclass(frozen=True)
class EpochChainAudit:
    """Structural and temporal integrity report for a plan_code chain."""

    plan_code: str
    total_epochs: int
    in_force_uids: tuple[str, ...]
    cyclic_links: bool
    colliding_pairs: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "plan_code": self.plan_code,
            "total_epochs": self.total_epochs,
            "in_force_uids": list(self.in_force_uids),
            "cyclic_links": self.cyclic_links,
            "colliding_pairs": [list(p) for p in self.colliding_pairs],
        }
