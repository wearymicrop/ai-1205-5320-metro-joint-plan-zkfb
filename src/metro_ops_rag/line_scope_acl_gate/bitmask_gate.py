"""Bitmask and depot intersection gate enforcing pre-retrieval line isolation."""

from __future__ import annotations

import hashlib
import json

from .contracts import (
    BitmaskScopeToken,
    DispatcherBadge,
    JointScopeVerdict,
    PlanScopeGap,
    PlanScopeRequirement,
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


def requirements_from_plan_rows(plan_rows: list[dict[str, object]]) -> tuple[PlanScopeRequirement, ...]:
    """Collapse raw epoch/step rows into one authorization requirement per plan_code."""
    merged: dict[str, dict[str, object]] = {}
    for row in plan_rows:
        plan_code = str(row.get("plan_code", ""))
        if not plan_code:
            continue
        line_mask = int(row.get("line_mask_int", 0))
        depots = {d.strip() for d in str(row.get("depot_codes_csv", "")).split(",") if d.strip()}
        bucket = merged.setdefault(plan_code, {"line_mask": 0, "depots": set()})
        bucket["line_mask"] = int(bucket["line_mask"]) | line_mask
        bucket["depots"].update(depots)  # type: ignore[union-attr]

    requirements: list[PlanScopeRequirement] = []
    for plan_code in sorted(merged):
        bucket = merged[plan_code]
        mask = int(bucket["line_mask"])  # type: ignore[arg-type]
        depots = tuple(sorted(bucket["depots"]))  # type: ignore[arg-type]
        bit_name = next((name for name, bit in LINE_BIT_TABLE.items() if bit and bit == mask), None)
        requirements.append(
            PlanScopeRequirement(
                plan_code=plan_code,
                plan_line_mask=mask,
                plan_depots=depots,
                line_bit_name=bit_name,
            )
        )
    return tuple(requirements)


def evaluate_joint_scope(
    badge: DispatcherBadge,
    requirements: list[PlanScopeRequirement] | tuple[PlanScopeRequirement, ...],
    query_epoch_sec: int,
) -> JointScopeVerdict:
    """Decide joint-plan sign-off scope at query_epoch_sec.

    A plan only counts as *fully granted* when BOTH gates pass on the dispatcher's
    permanent credential:

    * the permanent line bitmask overlaps the plan line bit, and
    * the permanent allowed depots intersect the plan depots.

    A temporary cross-line override may make a plan *retrievable* via the effective
    mask, but it can never satisfy joint sign-off: such a plan is reported as a
    ``JOINT_LINE_TEMPORARY_ONLY`` gap rather than granted. Once the override expires
    or is revoked, recomputation at the new epoch naturally moves the plan to
    ``LINE_MASK_MISMATCH`` / ``LINE_OVERRIDE_EXPIRED`` and refreshes the candidate set.
    """
    token = resolve_scope_token(badge, query_epoch_sec)
    permanent_mask = int(badge.line_mask_int)
    permanent_depots = set(badge.allowed_depots)
    effective_depots = set(token.effective_depots)

    gaps: list[PlanScopeGap] = []
    granted: list[str] = []
    gap_codes: list[str] = []

    for req in requirements:
        permanent_line_bits = permanent_mask & int(req.plan_line_mask)
        effective_line_bits = token.effective_line_mask & int(req.plan_line_mask)
        shared_depots = tuple(sorted(effective_depots & set(req.plan_depots)))
        permanent_depot_hit = tuple(sorted(permanent_depots & set(req.plan_depots)))
        temporary_line_only = effective_line_bits != 0 and permanent_line_bits == 0

        if permanent_line_bits != 0 and permanent_depot_hit:
            granted.append(req.plan_code)
            continue

        if effective_line_bits == 0:
            gap_code = "LINE_OVERRIDE_EXPIRED" if token.override_expired else "LINE_MASK_MISMATCH"
            explanation = (
                f"Plan {req.plan_code} line bit {req.plan_line_mask} has no overlap with effective mask "
                f"{token.effective_line_mask} at epoch {query_epoch_sec}."
            )
        elif not shared_depots:
            # Depot set is credential-wide and unaffected by a line override, so a depot
            # miss here is a genuine permanent DEPOT_SCOPE_MISMATCH rather than a temporary one.
            gap_code = "DEPOT_SCOPE_MISMATCH"
            explanation = (
                f"Plan {req.plan_code} depots {list(req.plan_depots)} do not intersect dispatcher depots "
                f"{sorted(effective_depots)}."
            )
        else:
            # Line reachable only via a still-valid temporary override (permanent bit absent):
            # retrieval may see it, but joint sign-off must not be released on this basis.
            gap_code = "JOINT_LINE_TEMPORARY_ONLY"
            explanation = (
                f"Plan {req.plan_code} line is reachable only through temporary override "
                f"(override_mask={badge.override_mask_int}, until={badge.override_until_epoch}); "
                "a single-line temporary authorization cannot release joint-plan sign-off."
            )

        gap_codes.append(req.plan_code)
        gaps.append(
            PlanScopeGap(
                plan_code=req.plan_code,
                plan_line_mask=int(req.plan_line_mask),
                plan_depots=tuple(req.plan_depots),
                granted=False,
                gap_code=gap_code,
                granted_via_temporary_override=temporary_line_only,
                matched_line_bits=effective_line_bits,
                matched_depots=shared_depots,
                explanation=explanation,
            )
        )

    return JointScopeVerdict(
        query_epoch_sec=int(query_epoch_sec),
        permanent_line_mask=permanent_mask,
        effective_line_mask=token.effective_line_mask,
        effective_depots=tuple(sorted(effective_depots)),
        override_expired=token.override_expired,
        required_plan_codes=tuple(req.plan_code for req in requirements),
        granted_plan_codes=tuple(granted),
        gap_plan_codes=tuple(gap_codes),
        plan_gaps=tuple(gaps),
    )
