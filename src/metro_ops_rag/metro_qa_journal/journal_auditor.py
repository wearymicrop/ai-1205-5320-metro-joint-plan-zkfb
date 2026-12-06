"""End-to-end metro dispatch pipeline and epoch-drift replay auditor."""

from __future__ import annotations

from ..action_cite_synth.contracts import ProposedActionRequest
from ..action_cite_synth.service import ActionCiteSynthService
from ..core.metro_wal_db import MetroWalLedger
from ..drill_epoch_store.service import DrillEpochStoreService
from ..incident_turn_parse.contracts import ThreadUtterance
from ..incident_turn_parse.service import IncidentTurnParseService
from ..line_scope_acl_gate.contracts import DispatcherBadge
from ..line_scope_acl_gate.service import LineScopeAclGateService
from ..playbook_dual_fetch.contracts import DualFetchQuery
from ..playbook_dual_fetch.service import PlaybookDualFetchService
from .contracts import (
    DispatchIncidentInput,
    DispatchJournalRecord,
    EpochReplayComparison,
)


def run_dispatch_workflow(
    item: DispatchIncidentInput,
    ledger: MetroWalLedger,
    parser_svc: IncidentTurnParseService,
    acl_svc: LineScopeAclGateService,
    epoch_svc: DrillEpochStoreService,
    fetch_svc: PlaybookDualFetchService,
    synth_svc: ActionCiteSynthService,
    persist_wal: bool = True,
) -> DispatchJournalRecord:
    """Execute turn parse -> bitmask ACL + epoch fetch -> action synthesis -> WAL journal."""
    parsed = parser_svc.parse_turn(
        incident_thread=item.incident_thread,
        turn_seq=item.turn_seq,
        utterance=item.utterance,
        prior_turns=list(item.prior_turns),
    )
    scope_tok = acl_svc.compile_token(item.badge, item.query_epoch_sec)
    fetch_res = fetch_svc.fetch(
        DualFetchQuery(
            query_text=parsed.expanded_query,
            search_tokens=parsed.search_tokens,
            badge=item.badge,
            query_epoch_sec=item.query_epoch_sec,
            limit=item.limit,
        )
    )

    bulletins: dict[str, str] = {}
    for hit in fetch_res.ranked_hits:
        if hit.epoch_uid not in bulletins:
            ep_row = epoch_svc.fetch_epoch(hit.epoch_uid)
            if ep_row is not None:
                bulletins[hit.epoch_uid] = str(ep_row["raw_bulletin"])

    in_hit_uids = {h.step_uid for h in fetch_res.ranked_hits}
    all_steps = ledger.query_all_steps()
    out_of_scope = [st for st in all_steps if st["step_uid"] not in in_hit_uids]

    # Order-level joint-plan authorization is opt-in via explicit joint_plan_codes.
    # A routine single-line follow-up keeps the original single-plan grounding path even
    # if the dispatcher happens to hold multiple line authorizations.
    joint_plan_codes = tuple(dict.fromkeys(item.joint_plan_codes))
    joint_verdict = None
    if len(joint_plan_codes) >= 2:
        scope_rows = [
            st for st in all_steps if str(st.get("plan_code", "")) in joint_plan_codes
        ]
        requirements = acl_svc.build_requirements(scope_rows)
        relevant_requirements = tuple(
            req for req in requirements if req.plan_code in joint_plan_codes
        )
        if len(relevant_requirements) >= 2:
            joint_verdict = acl_svc.evaluate_joint_scope(
                item.badge, relevant_requirements, item.query_epoch_sec
            )

    order_sheet = synth_svc.synthesize(
        requests=list(item.proposed_actions),
        fetch_result=fetch_res,
        authorized_line_mask=scope_tok.effective_line_mask,
        bulletins_by_epoch=bulletins,
        out_of_scope_steps=out_of_scope,
        joint_scope_verdict=joint_verdict,
    )

    payload = {
        "request": {
            "journal_uid": item.journal_uid,
            "incident_thread": item.incident_thread,
            "turn_seq": item.turn_seq,
            "utterance": item.utterance,
            "dispatcher_badge": item.badge.dispatcher_badge,
            "role_title": item.badge.role_title,
            "line_mask_int": item.badge.line_mask_int,
            "allowed_depots": list(item.badge.allowed_depots),
            "override_mask_int": item.badge.override_mask_int,
            "override_until_epoch": item.badge.override_until_epoch,
            "joint_plan_codes": list(joint_plan_codes),
            "query_epoch_sec": item.query_epoch_sec,
            "limit": item.limit,
            "prior_turns": [
                {"turn_seq": p.turn_seq, "utterance": p.utterance, "line_tag": p.line_tag}
                for p in item.prior_turns
            ],
            "proposed_actions": [
                {
                    "item_idx": a.item_idx,
                    "action_text": a.action_text,
                    "target_epoch_uid": a.target_epoch_uid,
                }
                for a in item.proposed_actions
            ],
        },
        "scope_snapshot": {
            "dispatcher_badge": scope_tok.dispatcher_badge,
            "effective_line_mask": scope_tok.effective_line_mask,
            "effective_depots": list(scope_tok.effective_depots),
            "scope_digest": scope_tok.scope_digest,
            "override_expired": scope_tok.override_expired,
            "query_epoch_sec": item.query_epoch_sec,
        },
        "parse_detail": parsed.as_dict(),
        "fetch_detail": fetch_res.as_dict(),
        "order_sheet": order_sheet.as_dict(),
    }

    ckpt_id = 0
    if persist_wal:
        ckpt_id = ledger.write_dispatch_journal(
            {
                "journal_uid": item.journal_uid,
                "incident_thread": item.incident_thread,
                "turn_seq": item.turn_seq,
                "dispatcher_badge": item.badge.dispatcher_badge,
                "query_epoch_sec": item.query_epoch_sec,
                "authorized_mask": scope_tok.effective_line_mask,
                "disposition_status": order_sheet.disposition_status,
                "payload": payload,
            }
        )

    return DispatchJournalRecord(
        journal_uid=item.journal_uid,
        incident_thread=item.incident_thread,
        turn_seq=item.turn_seq,
        dispatcher_badge=item.badge.dispatcher_badge,
        query_epoch_sec=item.query_epoch_sec,
        authorized_line_mask=scope_tok.effective_line_mask,
        expanded_query=parsed.expanded_query,
        disposition_status=order_sheet.disposition_status,
        checkpoint_id=ckpt_id,
        parse_detail=parsed.as_dict(),
        fetch_detail=fetch_res.as_dict(),
        order_sheet=order_sheet.as_dict(),
    )


def compare_journal_at_epoch(
    journal_uid: str,
    replay_epoch_sec: int | None,
    ledger: MetroWalLedger,
    parser_svc: IncidentTurnParseService,
    acl_svc: LineScopeAclGateService,
    epoch_svc: DrillEpochStoreService,
    fetch_svc: PlaybookDualFetchService,
    synth_svc: ActionCiteSynthService,
) -> EpochReplayComparison:
    """Re-evaluate a saved dispatch journal against current playbook epochs."""
    saved = ledger.load_dispatch_journal(journal_uid)
    if saved is None:
        raise ValueError(f"Unknown journal_uid: {journal_uid}")
    payload = saved["payload"]
    req = payload["request"]
    target_sec = int(replay_epoch_sec) if replay_epoch_sec is not None else int(req["query_epoch_sec"])

    prior = tuple(
        ThreadUtterance(
            turn_seq=int(p["turn_seq"]),
            utterance=str(p["utterance"]),
            line_tag=str(p.get("line_tag", "")),
        )
        for p in req.get("prior_turns", [])
    )
    actions = tuple(
        ProposedActionRequest(
            item_idx=int(a["item_idx"]),
            action_text=str(a["action_text"]),
            target_epoch_uid=a.get("target_epoch_uid"),
        )
        for a in req.get("proposed_actions", [])
    )
    badge = DispatcherBadge(
        dispatcher_badge=str(req["dispatcher_badge"]),
        role_title=str(req["role_title"]),
        line_mask_int=int(req["line_mask_int"]),
        allowed_depots=tuple(req["allowed_depots"]),
        # Persist and restore the full credential so a replay at the original epoch
        # reproduces the exact effective scope, including any temporary override.
        override_mask_int=int(req.get("override_mask_int", 0)),
        override_until_epoch=req.get("override_until_epoch"),
    )

    replayed = run_dispatch_workflow(
        DispatchIncidentInput(
            journal_uid=f"{journal_uid}#replay",
            incident_thread=str(req["incident_thread"]),
            turn_seq=int(req["turn_seq"]),
            utterance=str(req["utterance"]),
            badge=badge,
            query_epoch_sec=target_sec,
            proposed_actions=actions,
            prior_turns=prior,
            limit=int(req.get("limit", 5)),
            joint_plan_codes=tuple(req.get("joint_plan_codes", ())),
        ),
        ledger=ledger,
        parser_svc=parser_svc,
        acl_svc=acl_svc,
        epoch_svc=epoch_svc,
        fetch_svc=fetch_svc,
        synth_svc=synth_svc,
        persist_wal=False,
    )

    orig_sheet = payload["order_sheet"]
    new_sheet = replayed.order_sheet
    codes = tuple(r["rejection_code"] for r in new_sheet.get("rejected_actions", []))
    orig_status = str(orig_sheet["disposition_status"])
    curr_status = str(new_sheet["disposition_status"])
    orig_cnt = int(orig_sheet["verified_count"])
    curr_cnt = int(new_sheet["verified_count"])

    # Authorization scope drift: even when the own-line subset keeps the same status and
    # count, an expired/revoked override changes the outstanding gap (e.g. temporary-only
    # -> line mismatch). Surface it explicitly instead of hiding behind an equal status.
    prior_gap_codes = tuple(
        sorted(str(g.get("gap_code", "")) for g in orig_sheet.get("scope_gaps", []))
    )
    current_gap_codes = tuple(
        sorted(str(g.get("gap_code", "")) for g in new_sheet.get("scope_gaps", []))
    )
    scope_drift = prior_gap_codes != current_gap_codes
    sheet_drift = (orig_status != curr_status) or (orig_cnt != curr_cnt)

    return EpochReplayComparison(
        journal_uid=journal_uid,
        prior_status=orig_status,
        current_status=curr_status,
        epoch_drift=sheet_drift or scope_drift,
        prior_verified_count=orig_cnt,
        current_verified_count=curr_cnt,
        rejection_codes=codes,
        replay_epoch_sec=target_sec,
        prior_scope_gap_codes=prior_gap_codes,
        current_scope_gap_codes=current_gap_codes,
        scope_drift=scope_drift,
    )
