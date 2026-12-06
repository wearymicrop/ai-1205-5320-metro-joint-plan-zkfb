"""Service facade for zero-hallucination metro dispatch action-step synthesis."""

from __future__ import annotations

from ..line_scope_acl_gate.contracts import JointScopeVerdict
from ..playbook_dual_fetch.contracts import PlaybookFetchResult
from .contracts import DispatchOrderSheet, ProposedActionRequest
from .step_synthesizer import synthesize_dispatch_order


class ActionCiteSynthService:
    """Synthesizes line-scoped dispatch orders strictly backed by in-force action steps."""

    def __init__(self, min_entailment: float = 0.45, min_confidence: float = 0.05) -> None:
        self.min_entailment = float(min_entailment)
        self.min_confidence = float(min_confidence)

    def synthesize(
        self,
        requests: list[ProposedActionRequest],
        fetch_result: PlaybookFetchResult,
        authorized_line_mask: int,
        bulletins_by_epoch: dict[str, str] | None = None,
        out_of_scope_steps: list[dict[str, object]] | None = None,
        joint_scope_verdict: JointScopeVerdict | None = None,
    ) -> DispatchOrderSheet:
        return synthesize_dispatch_order(
            requests=requests,
            fetch_result=fetch_result,
            authorized_line_mask=authorized_line_mask,
            bulletins_by_epoch=bulletins_by_epoch,
            min_entailment=self.min_entailment,
            min_confidence=self.min_confidence,
            out_of_scope_steps=out_of_scope_steps,
            joint_scope_verdict=joint_scope_verdict,
        )
