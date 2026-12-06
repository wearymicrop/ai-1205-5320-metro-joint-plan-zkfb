"""Standard-library ThreadingHTTPServer API for metro_ops_rag."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .action_cite_synth.contracts import ProposedActionRequest
from .cli import assemble_metro_engine, preload_metro_epochs
from .core.metro_wal_db import EpochCasConflictError, MetroWalError, iso_to_epoch_sec
from .drill_epoch_store.contracts import EpochWindowCollision
from .incident_turn_parse.contracts import ThreadUtterance
from .line_scope_acl_gate.contracts import DispatcherBadge
from .metro_qa_journal.contracts import DispatchIncidentInput
from .playbook_dual_fetch.contracts import DualFetchQuery

ENDPOINT_SPECS: tuple[dict[str, str], ...] = (
    {"verb": "GET", "endpoint": "/healthz", "purpose": "Readiness probe and manifest SHA-256"},
    {"verb": "GET", "endpoint": "/routes", "purpose": "Inspect registered HTTP endpoints"},
    {"verb": "GET", "endpoint": "/v1/epochs", "purpose": "List emergency playbook epochs and chain audit"},
    {"verb": "POST", "endpoint": "/v1/epochs/transition", "purpose": "CAS switch playbook validity status"},
    {"verb": "POST", "endpoint": "/v1/acl/mask", "purpose": "Evaluate line bitmask and depot intersection"},
    {"verb": "POST", "endpoint": "/v1/playbooks/search", "purpose": "Bitmask + epoch pre-filtered RRF search"},
    {"verb": "POST", "endpoint": "/v1/dispatch/resolve", "purpose": "Synthesize grounded dispatch order"},
    {"verb": "GET", "endpoint": "/v1/journals/<journal_uid>", "purpose": "Fetch persisted dispatch journal"},
)

_JOURNAL_RE = re.compile(r"^/v1/journals/([A-Za-z0-9_.:#-]+)$")


def _badge_from_json(raw: dict[str, Any]) -> DispatcherBadge:
    return DispatcherBadge(
        dispatcher_badge=str(raw.get("dispatcher_badge", "DISP-HTTP")),
        role_title=str(raw.get("role_title", "DISPATCHER")),
        line_mask_int=int(raw["line_mask_int"]),
        allowed_depots=tuple(raw.get("allowed_depots", [])),
        override_mask_int=int(raw.get("override_mask_int", 0)),
        override_until_epoch=iso_to_epoch_sec(raw["override_until_utc"]) if raw.get("override_until_utc") else None,
    )


class MetroAppState:
    """In-process engine state attached to ThreadingHTTPServer."""

    def __init__(self, wal_db: str | Path, preload: bool = True) -> None:
        self.engine = assemble_metro_engine(wal_db)
        if preload:
            preload_metro_epochs(self.engine)


class MetroHttpRouter(BaseHTTPRequestHandler):
    """Regex-routed JSON HTTP handler for urban metro emergency RAG."""

    server_version = "MetroOpsRagServer/0.2"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    @property
    def app(self) -> MetroAppState:
        return self.server.metro_state  # type: ignore[attr-defined]

    def _reply(self, code: int, body: Any) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _json_body(self) -> dict[str, Any]:
        size = int(self.headers.get("Content-Length", "0"))
        if size <= 0:
            return {}
        return json.loads(self.rfile.read(size).decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/healthz":
            self._reply(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "metro_ops_rag",
                    "manifest_digest": self.app.engine["ledger"].manifest_digest(),
                },
            )
            return

        if path == "/routes":
            self._reply(HTTPStatus.OK, {"endpoints": list(ENDPOINT_SPECS)})
            return

        if path == "/v1/epochs":
            plan_code = query.get("plan_code", [None])[0]
            epochs = self.app.engine["ledger"].query_epochs(plan_code=plan_code)
            audit = self.app.engine["epochs"].audit_plan(plan_code).as_dict() if plan_code else None
            self._reply(HTTPStatus.OK, {"epochs": epochs, "chain_audit": audit})
            return

        if match := _JOURNAL_RE.match(path):
            uid = match.group(1)
            rec = self.app.engine["journal"].fetch_journal(uid)
            if rec is None:
                self._reply(HTTPStatus.NOT_FOUND, {"error": f"Journal not found: {uid}"})
                return
            self._reply(HTTPStatus.OK, rec)
            return

        self._reply(HTTPStatus.NOT_FOUND, {"error": f"Unsupported GET path: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            data = self._json_body()
        except Exception as err:
            self._reply(HTTPStatus.BAD_REQUEST, {"error": f"Malformed JSON: {err}"})
            return

        try:
            if path == "/v1/epochs/transition":
                updated = self.app.engine["epochs"].switch_epoch_status(
                    epoch_uid=str(data["epoch_uid"]),
                    expected_cas_generation=int(data["expected_cas_generation"]),
                    target_status=str(data["target_status"]),
                    valid_until_utc=data.get("valid_until_utc"),
                    mark_predecessor_superseded=bool(data.get("mark_predecessor_superseded", True)),
                )
                self._reply(HTTPStatus.OK, {"epoch": updated})
                return

            if path == "/v1/acl/mask":
                badge = _badge_from_json(data["badge"])
                epoch_sec = iso_to_epoch_sec(data["query_utc"])
                tok = self.app.engine["acl"].compile_token(badge, epoch_sec)
                outcome = self.app.engine["acl"].check_plan_scope(
                    badge,
                    plan_line_mask=int(data["plan_line_mask"]),
                    plan_depots_csv=str(data["plan_depots_csv"]),
                    query_epoch_sec=epoch_sec,
                )
                self._reply(
                    HTTPStatus.OK,
                    {
                        "permitted": outcome.permitted,
                        "reason": outcome.reason,
                        "effective_line_mask": tok.effective_line_mask,
                        "scope_digest": tok.scope_digest,
                    },
                )
                return

            if path == "/v1/playbooks/search":
                badge = _badge_from_json(data["badge"])
                epoch_sec = iso_to_epoch_sec(data["query_utc"])
                parsed = self.app.engine["parser"].parse_turn(
                    incident_thread=str(data.get("incident_thread", "INC-HTTP")),
                    turn_seq=int(data.get("turn_seq", 1)),
                    utterance=str(data["utterance"]),
                )
                fetched = self.app.engine["fetcher"].fetch(
                    DualFetchQuery(
                        query_text=parsed.expanded_query,
                        search_tokens=parsed.search_tokens,
                        badge=badge,
                        query_epoch_sec=epoch_sec,
                        limit=int(data.get("limit", 5)),
                    )
                )
                self._reply(HTTPStatus.OK, fetched.as_dict())
                return

            if path == "/v1/dispatch/resolve":
                badge = _badge_from_json(data["badge"])
                epoch_sec = iso_to_epoch_sec(data["query_utc"])
                prior = tuple(
                    ThreadUtterance(
                        turn_seq=int(p["turn_seq"]),
                        utterance=str(p["utterance"]),
                        line_tag=str(p.get("line_tag", "")),
                    )
                    for p in data.get("prior_turns", [])
                )
                actions = tuple(
                    ProposedActionRequest(
                        item_idx=int(a["item_idx"]),
                        action_text=str(a["action_text"]),
                        target_epoch_uid=a.get("target_epoch_uid"),
                    )
                    for a in data.get("proposed_actions", [])
                )
                rec = self.app.engine["journal"].dispatch_and_log(
                    DispatchIncidentInput(
                        journal_uid=str(data["journal_uid"]),
                        incident_thread=str(data["incident_thread"]),
                        turn_seq=int(data.get("turn_seq", 1)),
                        utterance=str(data["utterance"]),
                        badge=badge,
                        query_epoch_sec=epoch_sec,
                        proposed_actions=actions,
                        prior_turns=prior,
                        limit=int(data.get("limit", 5)),
                        joint_plan_codes=tuple(str(c) for c in data.get("joint_plan_codes", [])),
                    )
                )
                self._reply(HTTPStatus.OK, rec.as_dict())
                return

            self._reply(HTTPStatus.NOT_FOUND, {"error": f"Unsupported POST path: {path}"})
        except EpochCasConflictError as err:
            self._reply(HTTPStatus.CONFLICT, {"error": str(err), "code": "EPOCH_CAS_CONFLICT"})
        except EpochWindowCollision as err:
            self._reply(HTTPStatus.CONFLICT, {"error": str(err), "code": "EPOCH_COLLISION"})
        except (KeyError, ValueError, MetroWalError) as err:
            self._reply(HTTPStatus.BAD_REQUEST, {"error": str(err)})


def build_http_server(
    bind_host: str = "127.0.0.1",
    port: int = 8000,
    wal_db: str | Path | None = None,
    preload: bool = True,
) -> ThreadingHTTPServer:
    """Instantiate MetroHttpRouter ThreadingHTTPServer with initialized WAL state."""
    db_target = wal_db or (
        Path(os.environ.get("METRO_WAL_DIR", tempfile.gettempdir())) / "metro_ops_rag.sqlite"
    )
    app_state = MetroAppState(db_target, preload=preload)
    httpd = ThreadingHTTPServer((bind_host, int(port)), MetroHttpRouter)
    httpd.metro_state = app_state  # type: ignore[attr-defined]
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run metro_ops_rag ThreadingHTTPServer")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--wal-db", default="")
    ns = parser.parse_args(argv)
    srv = build_http_server(bind_host=ns.bind, port=ns.port, wal_db=ns.wal_db or None, preload=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
