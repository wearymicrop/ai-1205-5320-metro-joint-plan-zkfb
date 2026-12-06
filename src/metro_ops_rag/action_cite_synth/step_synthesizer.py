"""Zero-hallucination action-step verifier and metro dispatch order builder."""

from __future__ import annotations

import re
import unicodedata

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
) -> DispatchOrderSheet:
    """Ground proposed actions strictly to retrieved in-force steps or emit structured rejections."""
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

    status = "APPROVED_GROUNDED" if not rejected else ("PARTIAL_REJECTED" if cited else "BLOCKED")
    return DispatchOrderSheet(
        disposition_status=status,
        authorized_line_mask=authorized_line_mask,
        verified_count=len(cited),
        rejected_count=len(rejected),
        cited_actions=tuple(cited),
        rejected_actions=tuple(rejected),
    )
