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


@dataclass(frozen=True)
class PlanScopeRequirement:
    """Authorization envelope (line bit + depots) one joint playbook plan requires."""

    plan_code: str
    plan_line_mask: int
    plan_depots: tuple[str, ...]
    line_bit_name: str | None = None


@dataclass(frozen=True)
class PlanScopeGap:
    """Per-plan authorization verdict describing why full joint sign-off cannot cover it."""

    plan_code: str
    plan_line_mask: int
    plan_depots: tuple[str, ...]
    granted: bool
    gap_code: str
    granted_via_temporary_override: bool
    matched_line_bits: int
    matched_depots: tuple[str, ...]
    explanation: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "plan_code": self.plan_code,
            "plan_line_mask": self.plan_line_mask,
            "plan_depots": list(self.plan_depots),
            "granted": self.granted,
            "gap_code": self.gap_code,
            "granted_via_temporary_override": self.granted_via_temporary_override,
            "matched_line_bits": self.matched_line_bits,
            "matched_depots": list(self.matched_depots),
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class JointScopeVerdict:
    """Order-level joint-plan authorization verdict resolved at a fixed query epoch."""

    query_epoch_sec: int
    permanent_line_mask: int
    effective_line_mask: int
    effective_depots: tuple[str, ...]
    override_expired: bool
    required_plan_codes: tuple[str, ...]
    granted_plan_codes: tuple[str, ...]
    gap_plan_codes: tuple[str, ...]
    plan_gaps: tuple[PlanScopeGap, ...]

    @property
    def fully_authorized(self) -> bool:
        """True only when EVERY joint plan line is authorized and depots intersect."""
        return not self.gap_plan_codes

    def as_dict(self) -> dict[str, Any]:
        return {
            "query_epoch_sec": self.query_epoch_sec,
            "permanent_line_mask": self.permanent_line_mask,
            "effective_line_mask": self.effective_line_mask,
            "effective_depots": list(self.effective_depots),
            "override_expired": self.override_expired,
            "required_plan_codes": list(self.required_plan_codes),
            "granted_plan_codes": list(self.granted_plan_codes),
            "gap_plan_codes": list(self.gap_plan_codes),
            "fully_authorized": self.fully_authorized,
            "plan_gaps": [g.as_dict() for g in self.plan_gaps],
        }
