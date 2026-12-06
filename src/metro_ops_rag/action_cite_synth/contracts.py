"""Public contracts for zero-hallucination metro dispatch action synthesis."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..line_scope_acl_gate.contracts import JointScopeVerdict


@dataclass(frozen=True)
class ProposedActionRequest:
    """Candidate dispatch instruction submitted for citation grounding."""

    item_idx: int
    action_text: str
    target_epoch_uid: str | None = None


@dataclass(frozen=True)
class CitedActionStep:
    """Verified dispatch action step anchored to an in-force emergency playbook span."""

    item_idx: int
    action_text: str
    citation_tag: str
    step_uid: str
    epoch_uid: str
    plan_code: str
    line_mask_int: int
    char_begin: int
    char_finish: int
    entailment_score: float
    prob_weight: float
    span_verified: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_idx": self.item_idx,
            "action_text": self.action_text,
            "citation_tag": self.citation_tag,
            "step_uid": self.step_uid,
            "epoch_uid": self.epoch_uid,
            "plan_code": self.plan_code,
            "line_mask_int": self.line_mask_int,
            "char_begin": self.char_begin,
            "char_finish": self.char_finish,
            "entailment_score": self.entailment_score,
            "prob_weight": self.prob_weight,
            "span_verified": self.span_verified,
        }


@dataclass(frozen=True)
class RejectedActionItem:
    """Blocked instruction failing zero-hallucination, epoch validity, or line ACL checks."""

    item_idx: int
    action_text: str
    rejection_code: str
    explanation: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_idx": self.item_idx,
            "action_text": self.action_text,
            "rejection_code": self.rejection_code,
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class DispatchOrderSheet:
    """Final metro dispatch order containing only verified cited actions and rejection logs.

    Joint-plan sign-off semantics:

    * ``JOINT_FULLY_SIGNED``  - every required plan (both lines and depots) is covered by a
      current (permanent) authorization, so the whole joint order is released.
    * ``PARTIAL_SIGNED_WITH_GAPS`` - at least one executable, fully-authorized own-line step
      exists, so only that executable subset is signed while the authorization gap is attached.
    * ``BLOCKED`` - no fully-authorized executable subset survives; the entire order is withheld.
    """

    disposition_status: str
    authorized_line_mask: int
    verified_count: int
    rejected_count: int
    cited_actions: tuple[CitedActionStep, ...] = field(default_factory=tuple)
    rejected_actions: tuple[RejectedActionItem, ...] = field(default_factory=tuple)
    scope_verdict: JointScopeVerdict | None = None
    scope_gaps: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    gap_plan_codes: tuple[str, ...] = field(default_factory=tuple)
    signed_plan_codes: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "disposition_status": self.disposition_status,
            "authorized_line_mask": self.authorized_line_mask,
            "verified_count": self.verified_count,
            "rejected_count": self.rejected_count,
            "cited_actions": [c.as_dict() for c in self.cited_actions],
            "rejected_actions": [r.as_dict() for r in self.rejected_actions],
            "scope_verdict": self.scope_verdict.as_dict() if self.scope_verdict is not None else None,
            "scope_gaps": [dict(g) for g in self.scope_gaps],
            "gap_plan_codes": list(self.gap_plan_codes),
            "signed_plan_codes": list(self.signed_plan_codes),
        }
