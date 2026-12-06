"""Public contracts for metro line bitmask and depot scope ACL enforcement."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DispatcherBadge:
    """Dispatcher authorization credential combining line bitmask and permitted depots."""

    dispatcher_badge: str
    role_title: str
    line_mask_int: int
    allowed_depots: tuple[str, ...]
    override_mask_int: int = 0
    override_until_epoch: int | None = None


@dataclass(frozen=True)
class BitmaskScopeToken:
    """Resolved pre-filter bitmask and depot scope token computed at query epoch."""

    dispatcher_badge: str
    effective_line_mask: int
    effective_depots: tuple[str, ...]
    scope_digest: str
    override_expired: bool = False


@dataclass(frozen=True)
class ScopeCheckOutcome:
    """Line + depot authorization verdict for one playbook epoch."""

    permitted: bool
    reason: str
    matched_line_bits: int
    matched_depots: tuple[str, ...]


@dataclass(frozen=True)
class ScopeGateReport:
    """Audit summary of bitmask pre-filtering before ranking."""

    token: BitmaskScopeToken
    inspected_rows: int
    passed_rows: int
    blocked_epochs: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "dispatcher_badge": self.token.dispatcher_badge,
            "effective_line_mask": self.token.effective_line_mask,
            "effective_depots": list(self.token.effective_depots),
            "scope_digest": self.token.scope_digest,
            "override_expired": self.token.override_expired,
            "inspected_rows": self.inspected_rows,
            "passed_rows": self.passed_rows,
            "blocked_epochs": dict(self.blocked_epochs),
        }
