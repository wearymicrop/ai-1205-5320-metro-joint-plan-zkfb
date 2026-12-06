"""Service facade for metro line bitmask and depot scope ACL enforcement."""

from __future__ import annotations

from .bitmask_gate import (
    LINE_BIT_TABLE,
    apply_prefilter_gate,
    evaluate_bitmask_and_depot,
    evaluate_joint_scope,
    requirements_from_plan_rows,
    resolve_scope_token,
)
from .contracts import (
    BitmaskScopeToken,
    DispatcherBadge,
    JointScopeVerdict,
    PlanScopeRequirement,
    ScopeCheckOutcome,
    ScopeGateReport,
)


class LineScopeAclGateService:
    """Enforces metro line bitmask + depot isolation prior to playbook retrieval."""

    def encode_lines(self, line_names: list[str]) -> int:
        mask = 0
        for name in line_names:
            if name not in LINE_BIT_TABLE:
                raise ValueError(f"Unknown metro line identifier: {name}")
            mask |= LINE_BIT_TABLE[name]
        return mask

    def compile_token(self, badge: DispatcherBadge, query_epoch_sec: int) -> BitmaskScopeToken:
        return resolve_scope_token(badge, query_epoch_sec)

    def check_plan_scope(
        self,
        badge: DispatcherBadge,
        plan_line_mask: int,
        plan_depots_csv: str,
        query_epoch_sec: int,
    ) -> ScopeCheckOutcome:
        token = resolve_scope_token(badge, query_epoch_sec)
        return evaluate_bitmask_and_depot(token, plan_line_mask, plan_depots_csv)

    def gate_steps(
        self,
        badge: DispatcherBadge,
        candidate_steps: list[dict[str, object]],
        query_epoch_sec: int,
    ) -> tuple[list[dict[str, object]], ScopeGateReport]:
        return apply_prefilter_gate(badge, candidate_steps, query_epoch_sec)

    def build_requirements(self, plan_rows: list[dict[str, object]]) -> tuple[PlanScopeRequirement, ...]:
        return requirements_from_plan_rows(plan_rows)

    def evaluate_joint_scope(
        self,
        badge: DispatcherBadge,
        requirements: list[PlanScopeRequirement] | tuple[PlanScopeRequirement, ...],
        query_epoch_sec: int,
    ) -> JointScopeVerdict:
        return evaluate_joint_scope(badge, requirements, query_epoch_sec)
