"""Bitmask and depot intersection gate enforcing pre-retrieval line isolation."""

from __future__ import annotations

import hashlib
import json

from .contracts import (
    BitmaskScopeToken,
    DispatcherBadge,
    ScopeCheckOutcome,
    ScopeGateReport,
)

LINE_BIT_TABLE: dict[str, int] = {
    "LINE_01": 1 << 0,
    "LINE_02": 1 << 1,
    "LINE_04": 1 << 2,
    "LINE_06": 1 << 3,
    "LINE_10": 1 << 4,
    "NETWORK_CTRL": 0b11111,
}


def resolve_scope_token(badge: DispatcherBadge, query_epoch_sec: int) -> BitmaskScopeToken:
    """Compute effective line bitmask and depot set at query_epoch_sec."""
    if badge.line_mask_int <= 0:
        raise ValueError("dispatcher line_mask_int must be positive")
    eff_mask = int(badge.line_mask_int)
    override_expired = False
    if badge.override_mask_int > 0 and badge.override_until_epoch is not None:
        if int(query_epoch_sec) < int(badge.override_until_epoch):
            eff_mask |= int(badge.override_mask_int)
        else:
            override_expired = True

    depots = tuple(sorted(set(badge.allowed_depots)))
    digest = hashlib.blake2b(
        json.dumps(
            {
                "badge": badge.dispatcher_badge,
                "mask": eff_mask,
                "depots": list(depots),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8"),
        digest_size=16,
    ).hexdigest()
    return BitmaskScopeToken(
        dispatcher_badge=badge.dispatcher_badge,
        effective_line_mask=eff_mask,
        effective_depots=depots,
        scope_digest=digest,
        override_expired=override_expired,
    )


def evaluate_bitmask_and_depot(
    token: BitmaskScopeToken,
    plan_line_mask: int,
    plan_depots_csv: str,
) -> ScopeCheckOutcome:
    """Require non-zero line bitmask overlap AND non-empty depot intersection."""
    overlap_bits = int(token.effective_line_mask) & int(plan_line_mask)
    if overlap_bits == 0:
        reason = "LINE_OVERRIDE_EXPIRED" if token.override_expired else "LINE_MASK_MISMATCH"
        return ScopeCheckOutcome(
            permitted=False,
            reason=reason,
            matched_line_bits=0,
            matched_depots=(),
        )
    plan_depots = {d.strip() for d in plan_depots_csv.split(",") if d.strip()}
    shared_depots = tuple(sorted(set(token.effective_depots) & plan_depots))
    if not shared_depots:
        return ScopeCheckOutcome(
            permitted=False,
            reason="DEPOT_SCOPE_MISMATCH",
            matched_line_bits=overlap_bits,
            matched_depots=(),
        )
    return ScopeCheckOutcome(
        permitted=True,
        reason="SCOPE_GRANTED",
        matched_line_bits=overlap_bits,
        matched_depots=shared_depots,
    )


def apply_prefilter_gate(
    badge: DispatcherBadge,
    candidate_steps: list[dict[str, object]],
    query_epoch_sec: int,
) -> tuple[list[dict[str, object]], ScopeGateReport]:
    """Filter candidate action steps strictly BEFORE BM25/semantic scoring."""
    token = resolve_scope_token(badge, query_epoch_sec)
    passed: list[dict[str, object]] = []
    blocked: dict[str, str] = {}

    for step in candidate_steps:
        epoch_uid = str(step.get("epoch_uid", ""))
        plan_mask = int(step.get("line_mask_int", 0))
        depots_csv = str(step.get("depot_codes_csv", ""))
        outcome = evaluate_bitmask_and_depot(token, plan_mask, depots_csv)
        if outcome.permitted:
            passed.append(step)
        elif epoch_uid not in blocked:
            blocked[epoch_uid] = outcome.reason

    report = ScopeGateReport(
        token=token,
        inspected_rows=len(candidate_steps),
        passed_rows=len(passed),
        blocked_epochs=blocked,
    )
    return passed, report
