"""Command-line entrypoints for metro_ops_rag emergency dispatch grounding."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from .action_cite_synth.contracts import ProposedActionRequest
from .action_cite_synth.service import ActionCiteSynthService
from .core.metro_wal_db import EpochCasConflictError, MetroWalLedger, iso_to_epoch_sec
from .drill_epoch_store.contracts import EpochWindowCollision, PlaybookEpochSpec
from .drill_epoch_store.service import DrillEpochStoreService
from .incident_turn_parse.contracts import ThreadUtterance
from .incident_turn_parse.service import IncidentTurnParseService
from .line_scope_acl_gate.contracts import DispatcherBadge
from .line_scope_acl_gate.service import LineScopeAclGateService
from .metro_qa_journal.contracts import DispatchIncidentInput
from .metro_qa_journal.service import MetroQaJournalService
from .playbook_dual_fetch.contracts import DualFetchQuery, FetchEngineParams
from .playbook_dual_fetch.service import PlaybookDualFetchService
from .superseded_plan_ban.service import SupersededPlanBanService


def _repo_base() -> Path:
    return Path(__file__).resolve().parents[2]


def read_metro_policy(policy_file: Path | None = None) -> tuple[FetchEngineParams, float]:
    cfg_file = policy_file or Path(
        os.environ.get("METRO_POLICY_FILE", _repo_base() / "configs" / "metro_policy.json")
    )
    if not cfg_file.is_file():
        return FetchEngineParams(), 0.45
    obj = json.loads(cfg_file.read_text(encoding="utf-8"))
    params = FetchEngineParams(
        engine_tag=str(obj.get("engine_tag", "metro-ops-rag-v2")),
        rrf_smooth_k=int(obj.get("rrf_smooth_k", 45)),
        bm25_weight=float(obj.get("bm25_weight", 0.55)),
        semantic_weight=float(obj.get("semantic_weight", 0.45)),
        okapi_k1=float(obj.get("okapi_k1", 1.2)),
        okapi_b=float(obj.get("okapi_b", 0.7)),
        calibration_tau=float(obj.get("calibration_tau", 0.72)),
        default_limit=int(obj.get("default_limit", 5)),
        lru_capacity=int(obj.get("lru_capacity", 192)),
    )
    min_ent = float(obj.get("min_step_entailment", 0.45))
    return params, min_ent


def assemble_metro_engine(sqlite_path: str | Path, policy_file: Path | None = None) -> dict[str, Any]:
    params, min_ent = read_metro_policy(policy_file)
    ledger = MetroWalLedger(sqlite_path)
    parser = IncidentTurnParseService()
    acl = LineScopeAclGateService()
    epochs = DrillEpochStoreService(ledger)
    bans = SupersededPlanBanService(epochs)
    fetcher = PlaybookDualFetchService(ledger, acl, bans, params=params)
    synth = ActionCiteSynthService(min_entailment=min_ent)
    journal = MetroQaJournalService(ledger, parser, acl, epochs, fetcher, synth)
    return {
        "ledger": ledger,
        "parser": parser,
        "acl": acl,
        "epochs": epochs,
        "bans": bans,
        "fetcher": fetcher,
        "synth": synth,
        "journal": journal,
    }


def preload_metro_epochs(engine: dict[str, Any], sample_root: Path | None = None) -> int:
    data_dir = sample_root or (_repo_base() / "sample_data")
    epochs_file = data_dir / "emergency_epochs.json"
    if not epochs_file.is_file():
        return 0
    rows = json.loads(epochs_file.read_text(encoding="utf-8"))
    epoch_svc: DrillEpochStoreService = engine["epochs"]
    added = 0
    for row in rows:
        if engine["ledger"].get_epoch(row["epoch_uid"]) is not None:
            continue
        epoch_svc.register_epoch(
            PlaybookEpochSpec(
                epoch_uid=row["epoch_uid"],
                plan_code=row["plan_code"],
                revision_tag=int(row["revision_tag"]),
                supersedes_uid=row.get("supersedes_uid"),
                validity_status=row["validity_status"],
                valid_since_utc=row["valid_since_utc"],
                valid_until_utc=row.get("valid_until_utc"),
                line_mask_int=int(row["line_mask_int"]),
                depot_codes=tuple(row["depot_codes"]),
                headline=row["headline"],
                raw_bulletin=row["raw_bulletin"],
            )
        )
        added += 1
    return added


def cmd_demo(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db = args.wal_db or str(Path(tmpdir) / "metro_demo.sqlite")
        eng = assemble_metro_engine(db)
        loaded = preload_metro_epochs(eng)
        badge = DispatcherBadge(
            dispatcher_badge="DISP-L1-104",
            role_title="LINE1_TRAIN_DISPATCHER",
            line_mask_int=1,
            allowed_depots=("DEPOT_WEST", "OCC_CENTRAL"),
        )
        query_sec = iso_to_epoch_sec("2026-07-10T14:20:00Z")
        t1 = ThreadUtterance(
            turn_seq=1,
            utterance="1号线车次 T1042 在站点 STA-XJ-03 区间车载ATP失联超过35秒，故障码 FLT-CBTC-11，如何处置？",
        )
        rec1 = eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-DEMO-1",
                incident_thread="INC-DEMO-L1",
                turn_seq=1,
                utterance=t1.utterance,
                badge=badge,
                query_epoch_sec=query_sec,
                proposed_actions=(
                    ProposedActionRequest(
                        item_idx=1,
                        action_text="区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后限速25km/h以RM模式运行至前方站清客。",
                    ),
                ),
            )
        )
        rec2 = eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-DEMO-2",
                incident_thread="INC-DEMO-L1",
                turn_seq=2,
                utterance="该车次后续上行客车如何防护，何时恢复CBTC？",
                badge=badge,
                query_epoch_sec=query_sec + 120,
                prior_turns=(t1,),
                proposed_actions=(
                    ProposedActionRequest(
                        item_idx=1,
                        action_text="邻近折返站立即扣停后续上行客车并启用电话闭塞法。",
                    ),
                    ProposedActionRequest(
                        item_idx=2,
                        action_text="轨旁ZC重启并完成位置初始化后，方可恢复CBTC连续控制。",
                    ),
                ),
            )
        )
        return {
            "status": "ok",
            "command": "demo",
            "data": {
                "loaded_epochs": loaded,
                "turn_1": rec1.as_dict(),
                "turn_2": rec2.as_dict(),
            },
        }


def cmd_degraded(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db = args.wal_db or str(Path(tmpdir) / "metro_degraded.sqlite")
        eng = assemble_metro_engine(db)
        preload_metro_epochs(eng)

        l4_badge = DispatcherBadge(
            dispatcher_badge="DISP-L4-408",
            role_title="LINE4_TRAIN_DISPATCHER",
            line_mask_int=4,
            allowed_depots=("DEPOT_NORTH", "OCC_CENTRAL"),
        )
        query_sec = iso_to_epoch_sec("2026-07-10T15:00:00Z")
        blocked_rec = eng["journal"].dispatch_and_log(
            DispatchIncidentInput(
                journal_uid="JRN-DEG-1",
                incident_thread="INC-DEG-L4",
                turn_seq=1,
                utterance="1号线CBTC失联和NRM模式处置要求是什么？",
                badge=l4_badge,
                query_epoch_sec=query_sec,
                proposed_actions=(
                    ProposedActionRequest(
                        item_idx=1,
                        action_text="区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后限速25km/h以RM模式运行至前方站清客。",
                    ),
                    ProposedActionRequest(
                        item_idx=2,
                        action_text="允许司机不经OCC授权直接转入NRM非限制人工驾驶模式全速清客。",
                        target_epoch_uid="EP-L1-SIGNAL-R1",
                    ),
                ),
            )
        )

        cas_msg = ""
        try:
            eng["epochs"].switch_epoch_status("EP-L1-SIGNAL-R2", expected_cas_generation=88, target_status="REVOKED")
        except EpochCasConflictError as err:
            cas_msg = str(err)

        collision_msg = ""
        try:
            eng["epochs"].register_epoch(
                PlaybookEpochSpec(
                    epoch_uid="EP-L1-SIGNAL-COLLIDE",
                    plan_code="EM-L1-CBTC",
                    revision_tag=3,
                    supersedes_uid="EP-L1-SIGNAL-R2",
                    validity_status="IN_FORCE",
                    valid_since_utc="2026-04-01T00:00:00Z",
                    valid_until_utc=None,
                    line_mask_int=1,
                    depot_codes=("DEPOT_WEST",),
                    headline="Colliding epoch",
                    raw_bulletin="[S1] 测试碰撞。",
                )
            )
        except EpochWindowCollision as err:
            collision_msg = str(err)

        return {
            "status": "ok",
            "command": "degraded",
            "data": {
                "cross_line_and_superseded": blocked_rec.as_dict(),
                "cas_conflict": cas_msg,
                "epoch_collision": collision_msg,
            },
        }


def cmd_publish_epoch(args: argparse.Namespace) -> dict[str, Any]:
    eng = assemble_metro_engine(args.wal_db)
    raw_items = json.loads(Path(args.spec_json).read_text(encoding="utf-8"))
    items = raw_items if isinstance(raw_items, list) else [raw_items]
    out = []
    for item in items:
        out.append(
            eng["epochs"].register_epoch(
                PlaybookEpochSpec(
                    epoch_uid=item["epoch_uid"],
                    plan_code=item["plan_code"],
                    revision_tag=int(item["revision_tag"]),
                    supersedes_uid=item.get("supersedes_uid"),
                    validity_status=item["validity_status"],
                    valid_since_utc=item["valid_since_utc"],
                    valid_until_utc=item.get("valid_until_utc"),
                    line_mask_int=int(item["line_mask_int"]),
                    depot_codes=tuple(item["depot_codes"]),
                    headline=item["headline"],
                    raw_bulletin=item["raw_bulletin"],
                )
            )
        )
    return {"status": "ok", "command": "publish-epoch", "data": {"published": out}}


def cmd_dispatch_query(args: argparse.Namespace) -> dict[str, Any]:
    eng = assemble_metro_engine(args.wal_db)
    if args.preload:
        preload_metro_epochs(eng)
    badge = DispatcherBadge(
        dispatcher_badge=args.badge,
        role_title=args.role,
        line_mask_int=int(args.line_mask),
        allowed_depots=tuple(d.strip() for d in args.depots.split(",") if d.strip()),
    )
    query_sec = iso_to_epoch_sec(args.at_utc)
    parsed = eng["parser"].parse_turn(args.thread_id, 1, args.query)
    fetched = eng["fetcher"].fetch(
        DualFetchQuery(
            query_text=parsed.expanded_query,
            search_tokens=parsed.search_tokens,
            badge=badge,
            query_epoch_sec=query_sec,
            limit=args.limit,
        )
    )
    actions = [ProposedActionRequest(item_idx=idx + 1, action_text=txt) for idx, txt in enumerate(args.action or [])]
    if not actions and fetched.ranked_hits:
        actions = [ProposedActionRequest(item_idx=1, action_text=fetched.ranked_hits[0].step_content)]
    rec = eng["journal"].dispatch_and_log(
        DispatchIncidentInput(
            journal_uid=args.journal_uid,
            incident_thread=args.thread_id,
            turn_seq=1,
            utterance=args.query,
            badge=badge,
            query_epoch_sec=query_sec,
            proposed_actions=tuple(actions),
            limit=args.limit,
        )
    )
    return {"status": "ok", "command": "dispatch-query", "data": rec.as_dict()}


def entrypoint(argv: list[str] | None = None) -> int:
    top = argparse.ArgumentParser(prog="metro-ops-rag", description="Urban metro emergency playbook RAG CLI")
    sub = top.add_subparsers(dest="subcmd", required=True)

    p_demo = sub.add_parser("demo", help="Run multi-turn Line-1 ATP emergency dispatch demo")
    p_demo.add_argument("--wal-db", default="")
    p_demo.set_defaults(func=cmd_demo)

    p_deg = sub.add_parser("degraded", help="Run cross-line, superseded ban, CAS, and epoch collision checks")
    p_deg.add_argument("--wal-db", default="")
    p_deg.set_defaults(func=cmd_degraded)

    p_pub = sub.add_parser("publish-epoch", help="Register playbook epoch JSON into WAL ledger")
    p_pub.add_argument("--wal-db", required=True)
    p_pub.add_argument("--spec-json", required=True)
    p_pub.set_defaults(func=cmd_publish_epoch)

    p_q = sub.add_parser("dispatch-query", help="Resolve dispatcher query and synthesize dispatch order")
    p_q.add_argument("--wal-db", required=True)
    p_q.add_argument("--line-mask", type=int, required=True)
    p_q.add_argument("--depots", default="OCC_CENTRAL")
    p_q.add_argument("--badge", default="DISP-CLI-01")
    p_q.add_argument("--role", default="DISPATCHER")
    p_q.add_argument("--thread-id", default="INC-CLI-01")
    p_q.add_argument("--journal-uid", default="JRN-CLI-01")
    p_q.add_argument("--query", required=True)
    p_q.add_argument("--at-utc", default="2026-07-10T12:00:00Z")
    p_q.add_argument("--limit", type=int, default=5)
    p_q.add_argument("--action", action="append")
    p_q.add_argument("--preload", action="store_true")
    p_q.set_defaults(func=cmd_dispatch_query)

    ns = top.parse_args(argv)
    output = ns.func(ns)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(entrypoint())
