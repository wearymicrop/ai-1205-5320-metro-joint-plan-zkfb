"""Service facade for banning superseded and revoked emergency playbooks."""

from __future__ import annotations

from typing import Any

from ..drill_epoch_store.service import DrillEpochStoreService
from .ban_enforcer import build_plan_ban_matrix, check_step_ban_status, screen_banned_steps
from .contracts import BanDecision, BanReport, BanRules, PlanBanMatrix


class SupersededPlanBanService:
    """Prevents superseded, revoked, or out-of-epoch emergency plans from surfacing."""

    def __init__(self, epoch_service: DrillEpochStoreService, rules: BanRules | None = None) -> None:
        self.epoch_service = epoch_service
        self.rules = rules or BanRules()

    def filter_in_force_steps(
        self,
        steps: list[dict[str, Any]],
        query_epoch_sec: int,
    ) -> tuple[list[dict[str, Any]], BanReport]:
        return screen_banned_steps(steps, query_epoch_sec, self.epoch_service, rules=self.rules)

    def check_step_status(
        self,
        epoch_uid: str,
        step_uid: str,
        query_epoch_sec: int,
    ) -> BanDecision:
        return check_step_ban_status(epoch_uid, step_uid, query_epoch_sec, self.epoch_service, rules=self.rules)

    def inspect_plan_bans(self, plan_code: str, query_epoch_sec: int) -> PlanBanMatrix:
        return build_plan_ban_matrix(plan_code, query_epoch_sec, self.epoch_service, rules=self.rules)
