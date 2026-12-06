"""Zero-hallucination action-step verifier and metro dispatch order builder."""

from __future__ import annotations

import re
import unicodedata

from ..line_scope_acl_gate.contracts import JointScopeVerdict
from ..playbook_dual_fetch.contracts import PlaybookFetchResult, RankedStepHit
from .contracts import (
    CitedActionStep,
    DispatchOrderSheet,
    ProposedActionRequest,
    RejectedActionItem,
)


def _extract_atoms(text: str) -> set[str]:
    norm = unicodedata.normalize("NFKC", text).lower()
    atoms: set[str] = set()
    for w in re.findall(r"[a-z0-9]+(?:[./_-][a-z0-9]+)*", norm):
        atoms.add(w)
    for han in re.findall(r"[\u4e00-\u9fff]+", norm):
        if len(han) <= 2:
            atoms.add(han)
        else:
            for idx in range(len(han) - 1):
                atoms.add(han[idx : idx + 2])
    return atoms


def _entailment_ratio(proposed: str, source_step: str) -> float:
    p_atoms = _extract_atoms(proposed)
    if not p_atoms:
        return 0.0
    s_atoms = _extract_atoms(source_step)
    if not s_atoms:
        return 0.0
    return round(len(p_atoms & s_atoms) / len(p_atoms), 6)


def verify_bulletin_span(bulletins_by_epoch: dict[str, str], hit: RankedStepHit) -> bool:
    """Confirm stored [char_begin, char_finish) slices raw bulletin verbatim."""
    raw = bulletins_by_epoch.get(hit.epoch_uid)
    if raw is None:
        return True
    if hit.char_begin < 0 or hit.char_finish > len(raw) or hit.char_begin >= hit.char_finish:
        return False
    return raw[hit.char_begin : hit.char_finish] == hit.step_content


def synthesize_dispatch_order(
    requests: list[ProposedActionRequest],
    fetch_result: PlaybookFetchResult,
    authorized_line_mask: int,
    bulletins_by_epoch: dict[str, str] | None = None,
    min_entailment: float = 0.45,
    min_confidence: float = 0.05,
    out_of_scope_steps: list[dict[str, object]] | None = None,
    joint_scope_verdict: JointScopeVerdict | None = None,
) -> DispatchOrderSheet:
    """Ground proposed actions strictly to retrieved in-force steps or emit structured rejections.

    When ``joint_scope_verdict`` spans more than one plan (a two-line joint playbook), the
    order-level authorization gate below enforces:

    * full sign-off only when every plan's line AND depot are covered by a current permanent
      authorization (a single-line temporary override never releases the joint order);
    * partial sign-off of the fully-authorized own-line subset with an attached gap list when
      at least one such executable step survives;
    * whole-order blocking when no fully-authorized executable subset remains.
    """
    if not requests:
        return DispatchOrderSheet(
            disposition_status="REJECTED_EMPTY_ACTIONS",
            authorized_line_mask=authorized_line_mask,
            verified_count=0,
            rejected_count=1,
            rejected_actions=(
                RejectedActionItem(
                    item_idx=0,
                    action_text="",
                    rejection_code="NO_ACTIONS_SUBMITTED",
                    explanation="Dispatch order cannot be synthesized with zero action items.",
                ),
            ),
            scope_verdict=joint_scope_verdict,
        )

    bulletins = bulletins_by_epoch or {}
    banned_uids = {n.epoch_uid for n in fetch_result.banned_notices}
    cited: list[CitedActionStep] = []
    rejected: list[RejectedActionItem] = []

    for req in requests:
        if req.target_epoch_uid and req.target_epoch_uid in banned_uids:
            rejected.append(
                RejectedActionItem(
                    item_idx=req.item_idx,
                    action_text=req.action_text,
                    rejection_code="SUPERSEDED_PLAN_CITED",
                    explanation=f"Target epoch {req.target_epoch_uid} is superseded, revoked, or inactive.",
                )
            )
            continue

        matched_hit: RankedStepHit | None = None
        best_ent = -1.0
        for hit in fetch_result.ranked_hits:
            if req.target_epoch_uid and hit.epoch_uid != req.target_epoch_uid:
                continue
            ent = _entailment_ratio(req.action_text, hit.step_content)
            if ent > best_ent:
                best_ent = ent
                matched_hit = hit

        if matched_hit is not None and best_ent >= min_entailment and matched_hit.prob_weight >= min_confidence:
            if not verify_bulletin_span(bulletins, matched_hit):
                rejected.append(
                    RejectedActionItem(
                        item_idx=req.item_idx,
                        action_text=req.action_text,
                        rejection_code="BULLETIN_SPAN_DRIFT",
                        explanation=f"Raw bulletin span [{matched_hit.char_begin}:{matched_hit.char_finish}] mismatch on {matched_hit.step_uid}.",
                    )
                )
            else:
                cited.append(
                    CitedActionStep(
                        item_idx=req.item_idx,
                        action_text=req.action_text,
                        citation_tag=f"[{matched_hit.plan_code}#S{matched_hit.step_ordinal:02d}]",
                        step_uid=matched_hit.step_uid,
                        epoch_uid=matched_hit.epoch_uid,
                        plan_code=matched_hit.plan_code,
                        line_mask_int=matched_hit.line_mask_int,
                        char_begin=matched_hit.char_begin,
                        char_finish=matched_hit.char_finish,
                        entailment_score=best_ent,
                        prob_weight=matched_hit.prob_weight,
                        span_verified=True,
                    )
                )
            continue

        code = "UNBACKED_DISPATCH_ACTION"
        reason = f"Best in-force step entailment {max(0.0, best_ent):.3f} below threshold {min_entailment}."
        if out_of_scope_steps:
            top_bad_ent = 0.0
            top_bad_row: dict[str, object] | None = None
            for row in out_of_scope_steps:
                ent = _entailment_ratio(req.action_text, str(row.get("step_content", "")))
                if ent > top_bad_ent:
                    top_bad_ent = ent
                    top_bad_row = row
            if top_bad_row is not None and top_bad_ent >= min_entailment:
                st = str(top_bad_row.get("validity_status", ""))
                ep = str(top_bad_row.get("epoch_uid", ""))
                if st in {"SUPERSEDED", "REVOKED", "DRAFT"}:
                    code = "SUPERSEDED_PLAN_CITED"
                    reason = f"Action aligns with {st} playbook {ep} (entailment={top_bad_ent:.3f})."
                else:
                    code = "CROSS_LINE_SCOPE_VIOLATION"
                    reason = f"Action aligns with out-of-scope line/depot playbook {ep} (entailment={top_bad_ent:.3f})."

        rejected.append(
            RejectedActionItem(
                item_idx=req.item_idx,
                action_text=req.action_text,
                rejection_code=code,
                explanation=reason,
            )
        )

    cited, rejected, scope_gap_dicts, signed_plans, status = _apply_joint_signoff_gate(
        cited=cited,
        rejected=rejected,
        joint_scope_verdict=joint_scope_verdict,
    )

    return DispatchOrderSheet(
        disposition_status=status,
        authorized_line_mask=authorized_line_mask,
        verified_count=len(cited),
        rejected_count=len(rejected),
        cited_actions=tuple(cited),
        rejected_actions=tuple(rejected),
        scope_verdict=joint_scope_verdict,
        scope_gaps=tuple(scope_gap_dicts),
        gap_plan_codes=tuple(joint_scope_verdict.gap_plan_codes) if joint_scope_verdict else (),
        signed_plan_codes=tuple(signed_plans),
    )


def _apply_joint_signoff_gate(
    cited: list[CitedActionStep],
    rejected: list[RejectedActionItem],
    joint_scope_verdict: JointScopeVerdict | None,
) -> tuple[
    list[CitedActionStep],
    list[RejectedActionItem],
    list[dict[str, object]],
    list[str],
    str,
]:
    """Apply order-level joint-plan authorization over the per-step grounding results."""
    # Backward-compatible single-plan path: keep the original grounded/partial/blocked statuses.
    if joint_scope_verdict is None or len(joint_scope_verdict.required_plan_codes) <= 1:
        status = (
            "APPROVED_GROUNDED"
            if not rejected
            else ("PARTIAL_REJECTED" if cited else "BLOCKED")
        )
        return cited, rejected, [], sorted({c.plan_code for c in cited}), status

    gap_by_plan = {gap.plan_code: gap for gap in joint_scope_verdict.plan_gaps}
    scope_gap_dicts = [gap.as_dict() for gap in joint_scope_verdict.plan_gaps]
    granted_plans = set(joint_scope_verdict.granted_plan_codes)

    # A temporary override may have let a step survive retrieval, but it can never be
    # signed off as part of the joint order: strip those citations into structured rejections.
    retained: list[CitedActionStep] = []
    for step in cited:
        if step.plan_code in granted_plans:
            retained.append(step)
            continue
        gap = gap_by_plan.get(step.plan_code)
        rejected.append(
            RejectedActionItem(
                item_idx=step.item_idx,
                action_text=step.action_text,
                rejection_code=gap.gap_code if gap is not None else "JOINT_SCOPE_INCOMPLETE",
                explanation=(
                    gap.explanation
                    if gap is not None
                    else f"Plan {step.plan_code} lacks current authorization for joint sign-off."
                ),
            )
        )

    signed_plans = sorted({step.plan_code for step in retained})

    if joint_scope_verdict.fully_authorized:
        # Both lines and depots currently authorized: release the whole joint order.
        status = "JOINT_FULLY_SIGNED" if not rejected else "PARTIAL_REJECTED"
        return retained, rejected, scope_gap_dicts, signed_plans, status

    if retained:
        # Authorization incomplete but the own-line executable subset is complete:
        # sign only that subset and attach the outstanding authorization gaps.
        status = "PARTIAL_SIGNED_WITH_GAPS"
        return retained, rejected, scope_gap_dicts, signed_plans, status

    # No fully-authorized executable subset survives: withhold the entire order.
    status = "BLOCKED"
    return retained, rejected, scope_gap_dicts, signed_plans, status
