"""Epoch validity screener and superseded playbook ban enforcer."""

from __future__ import annotations

from typing import Any

from ..drill_epoch_store.service import DrillEpochStoreService
from .contracts import (
    BanDecision,
    BannedPlanNotice,
    BanReport,
    BanRules,
    PlanBanMatrix,
    ReplacementHop,
)


def screen_banned_steps(
    steps: list[dict[str, Any]],
    query_epoch_sec: int,
    epoch_service: DrillEpochStoreService,
    rules: BanRules | None = None,
) -> tuple[list[dict[str, Any]], BanReport]:
    """Strip any action steps belonging to superseded, revoked, or out-of-epoch playbooks."""
    cfg = rules or BanRules()
    valid_steps: list[dict[str, Any]] = []
    notices_map: dict[str, BannedPlanNotice] = {}
    memo: dict[str, tuple[bool, str, str | None]] = {}

    for step in steps:
        epoch_uid = str(step["epoch_uid"])
        plan_code = str(step["plan_code"])
        status = str(step["validity_status"])
        if epoch_uid not in memo:
            pt = epoch_service.check_at_epoch(epoch_uid, query_epoch_sec)
            if status in cfg.banned_statuses:
                allowed = False
                reason = f"PLAN_BANNED:{status}"
            elif not pt.active_at_epoch:
                allowed = False
                reason = f"EPOCH_INACTIVE:{pt.diagnostic_code}"
            else:
                allowed = True
                reason = "IN_FORCE"

            replacement_uid: str | None = None
            if not allowed and cfg.suggest_replacement:
                active = epoch_service.resolve_in_force_epoch(plan_code, query_epoch_sec)
                if active is not None and str(active["epoch_uid"]) != epoch_uid:
                    replacement_uid = str(active["epoch_uid"])
            memo[epoch_uid] = (allowed, reason, replacement_uid)

        allowed, reason, replacement_uid = memo[epoch_uid]
        if allowed:
            valid_steps.append(step)
        elif epoch_uid not in notices_map:
            notices_map[epoch_uid] = BannedPlanNotice(
                epoch_uid=epoch_uid,
                plan_code=plan_code,
                validity_status=status,
                ban_reason=reason,
                replacement_epoch_uid=replacement_uid,
                query_epoch_sec=int(query_epoch_sec),
            )

    report = BanReport(
        query_epoch_sec=int(query_epoch_sec),
        examined_steps=len(steps),
        in_force_steps=len(valid_steps),
        banned_notices=tuple(notices_map[k] for k in sorted(notices_map)),
    )
    return valid_steps, report


def check_step_ban_status(
    epoch_uid: str,
    step_uid: str,
    query_epoch_sec: int,
    epoch_service: DrillEpochStoreService,
    rules: BanRules | None = None,
) -> BanDecision:
    """Verify whether a specific playbook epoch is currently unbanned and active."""
    cfg = rules or BanRules()
    row = epoch_service.fetch_epoch(epoch_uid)
    if row is None:
        return BanDecision(epoch_uid=epoch_uid, step_uid=step_uid, allowed=False, ban_reason="UNKNOWN_EPOCH")
    pt = epoch_service.check_at_epoch(epoch_uid, query_epoch_sec)
    status = str(row["validity_status"])
    if status in cfg.banned_statuses or not pt.active_at_epoch:
        active = epoch_service.resolve_in_force_epoch(str(row["plan_code"]), query_epoch_sec)
        repl = str(active["epoch_uid"]) if active and str(active["epoch_uid"]) != epoch_uid else None
        reason = f"PLAN_BANNED:{status}" if status in cfg.banned_statuses else f"EPOCH_INACTIVE:{pt.diagnostic_code}"
        return BanDecision(
            epoch_uid=epoch_uid,
            step_uid=step_uid,
            allowed=False,
            ban_reason=reason,
            replacement_epoch_uid=repl,
        )
    return BanDecision(epoch_uid=epoch_uid, step_uid=step_uid, allowed=True, ban_reason="IN_FORCE")


def build_plan_ban_matrix(
    plan_code: str,
    query_epoch_sec: int,
    epoch_service: DrillEpochStoreService,
    rules: BanRules | None = None,
) -> PlanBanMatrix:
    """Build full supersession replacement hops and banned epoch inventory for a plan_code."""
    cfg = rules or BanRules()
    rows = epoch_service.list_epochs(plan_code)
    successor_by_prev: dict[str, str] = {}
    for row in rows:
        pred = row.get("supersedes_uid")
        if pred:
            successor_by_prev[str(pred)] = str(row["epoch_uid"])

    active = epoch_service.resolve_in_force_epoch(plan_code, query_epoch_sec)
    active_uid = str(active["epoch_uid"]) if active is not None else None

    banned_uids: list[str] = []
    hops: list[ReplacementHop] = []
    for row in rows:
        uid = str(row["epoch_uid"])
        status = str(row["validity_status"])
        pt = epoch_service.check_at_epoch(uid, query_epoch_sec)
        if status in cfg.banned_statuses or not pt.active_at_epoch:
            banned_uids.append(uid)
            next_uid = successor_by_prev.get(uid)
            hops.append(
                ReplacementHop(
                    source_epoch_uid=uid,
                    next_epoch_uid=next_uid,
                    source_status=status,
                    terminal_active_uid=active_uid if cfg.suggest_replacement else None,
                )
            )
    return PlanBanMatrix(
        plan_code=plan_code,
        query_epoch_sec=int(query_epoch_sec),
        active_epoch_uid=active_uid,
        banned_epoch_uids=tuple(banned_uids),
        hops=tuple(hops),
    )
