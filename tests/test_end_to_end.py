"""End-to-end CLI and ThreadingHTTPServer integration tests for metro_ops_rag."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from metro_ops_rag.cli import entrypoint as cli_entrypoint
from metro_ops_rag.server import build_http_server


class TestEndToEndMetroOpsRag(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.wal_db = Path(self.tmpdir.name) / "e2e_metro.sqlite"
        self.srv = build_http_server(bind_host="127.0.0.1", port=0, wal_db=self.wal_db, preload=True)
        self.port = self.srv.server_address[1]
        self.worker = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.worker.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.worker.join(timeout=3.0)
        self.tmpdir.cleanup()

    def _call_api(self, verb: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(url, data=raw, headers=headers, method=verb)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_healthz_and_routes_endpoints(self) -> None:
        code, health = self._call_api("GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])
        self.assertEqual(health["service"], "metro_ops_rag")

        rc, routes = self._call_api("GET", "/routes")
        self.assertEqual(rc, 200)
        eps = {e["endpoint"] for e in routes["endpoints"]}
        self.assertIn("/v1/dispatch/resolve", eps)
        self.assertIn("/v1/epochs/transition", eps)

    def test_http_dispatch_resolve_and_fetch_journal(self) -> None:
        code, res = self._call_api(
            "POST",
            "/v1/dispatch/resolve",
            {
                "journal_uid": "JRN-HTTP-1",
                "incident_thread": "INC-HTTP-1",
                "turn_seq": 1,
                "utterance": "1号线车次 T1042 ATP失联35秒，如何以RM模式清客？",
                "query_utc": "2026-07-10T14:00:00Z",
                "badge": {
                    "dispatcher_badge": "DISP-L1-104",
                    "role_title": "L1",
                    "line_mask_int": 1,
                    "allowed_depots": ["DEPOT_WEST", "OCC_CENTRAL"],
                },
                "proposed_actions": [
                    {
                        "item_idx": 1,
                        "action_text": "区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后限速25km/h以RM模式运行至前方站清客。",
                    }
                ],
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["disposition_status"], "APPROVED_GROUNDED")

        code_g, saved = self._call_api("GET", "/v1/journals/JRN-HTTP-1")
        self.assertEqual(code_g, 200)
        self.assertEqual(saved["journal_uid"], "JRN-HTTP-1")

    def test_http_bitmask_isolation_and_cas_conflict_409(self) -> None:
        code, search = self._call_api(
            "POST",
            "/v1/playbooks/search",
            {
                "utterance": "1号线CBTC失联和4号线防汛挡水板",
                "query_utc": "2026-07-10T14:00:00Z",
                "badge": {
                    "dispatcher_badge": "DISP-L10-912",
                    "role_title": "L10",
                    "line_mask_int": 16,
                    "allowed_depots": ["DEPOT_SOUTH", "OCC_CENTRAL"],
                },
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(all(h["line_mask_int"] == 16 for h in search["ranked_hits"]))

        c_code, err = self._call_api(
            "POST",
            "/v1/epochs/transition",
            {"epoch_uid": "EP-L1-SIGNAL-R2", "expected_cas_generation": 44, "target_status": "REVOKED"},
        )
        self.assertEqual(c_code, 409)
        self.assertEqual(err["code"], "EPOCH_CAS_CONFLICT")

    def test_http_joint_plan_temporary_override_partial_signoff(self) -> None:
        line1_action = (
            "区间列车车载ATP失联超过30秒时，严禁擅自切除ATP，必须经OCC行调核实进路后"
            "限速25km/h以RM模式运行至前方站清客。"
        )
        line2_action = (
            "列车迫停隧道发生火警时，环调必须按乘客疏散逆风原则启动区间风机，迎面风速控制在2.0m/s以上。"
        )
        code, res = self._call_api(
            "POST",
            "/v1/dispatch/resolve",
            {
                "journal_uid": "JRN-JOINT-HTTP-1",
                "incident_thread": "INC-JOINT-HTTP-1",
                "turn_seq": 1,
                "utterance": "1号线与2号线换乘故障联合处置如何下发？",
                "query_utc": "2026-07-10T14:00:00Z",
                "joint_plan_codes": ["EM-L1-CBTC", "EM-L2-VENT"],
                "badge": {
                    "dispatcher_badge": "DISP-L1-104",
                    "role_title": "LINE1",
                    "line_mask_int": 1,
                    "allowed_depots": ["DEPOT_WEST", "DEPOT_EAST", "OCC_CENTRAL"],
                    "override_mask_int": 2,
                    "override_until_utc": "2026-07-10T15:00:00Z",
                },
                "proposed_actions": [
                    {"item_idx": 1, "action_text": line1_action},
                    {"item_idx": 2, "action_text": line2_action},
                ],
            },
        )
        self.assertEqual(code, 200)
        sheet = res["order_sheet"]
        self.assertEqual(sheet["disposition_status"], "PARTIAL_SIGNED_WITH_GAPS")
        self.assertEqual(sheet["verified_count"], 1)
        self.assertEqual(sheet["signed_plan_codes"], ["EM-L1-CBTC"])
        self.assertEqual(sheet["gap_plan_codes"], ["EM-L2-VENT"])
        self.assertEqual(sheet["scope_gaps"][0]["gap_code"], "JOINT_LINE_TEMPORARY_ONLY")

    def test_cli_demo_returns_grounded_turns(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_entrypoint(["demo"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["command"], "demo")
        self.assertEqual(out["data"]["turn_1"]["disposition_status"], "APPROVED_GROUNDED")
        self.assertEqual(out["data"]["turn_2"]["disposition_status"], "APPROVED_GROUNDED")

    def test_cli_degraded_triggers_all_guards(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_entrypoint(["degraded"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["data"]["cross_line_and_superseded"]["disposition_status"], "BLOCKED")
        self.assertIn("CAS generation mismatch", out["data"]["cas_conflict"])
        self.assertIn("collision", out["data"]["epoch_collision"])

    def test_cli_publish_epoch_and_dispatch_query(self) -> None:
        spec_path = Path(self.tmpdir.name) / "new_epoch.json"
        spec_path.write_text(
            json.dumps(
                {
                    "epoch_uid": "EP-L6-PWR-1",
                    "plan_code": "EM-L6-PWR",
                    "revision_tag": 1,
                    "supersedes_uid": None,
                    "validity_status": "IN_FORCE",
                    "valid_since_utc": "2026-01-01T00:00:00Z",
                    "valid_until_utc": None,
                    "line_mask_int": 8,
                    "depot_codes": ["OCC_CENTRAL"],
                    "headline": "Line 6 Traction Power Outage",
                    "raw_bulletin": "[S1] 6号线全线接触网失电超过5分钟时由OCC组织就近清客。",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cli_db = Path(self.tmpdir.name) / "cli_metro.sqlite"
        b1 = io.StringIO()
        with redirect_stdout(b1):
            rc1 = cli_entrypoint(["publish-epoch", "--wal-db", str(cli_db), "--spec-json", str(spec_path)])
        self.assertEqual(rc1, 0)
        self.assertEqual(json.loads(b1.getvalue())["data"]["published"][0]["epoch_uid"], "EP-L6-PWR-1")

        b2 = io.StringIO()
        with redirect_stdout(b2):
            rc2 = cli_entrypoint(
                [
                    "dispatch-query",
                    "--wal-db",
                    str(cli_db),
                    "--line-mask",
                    "8",
                    "--depots",
                    "OCC_CENTRAL",
                    "--query",
                    "6号线全线接触网失电",
                    "--action",
                    "6号线全线接触网失电超过5分钟时由OCC组织就近清客。",
                ]
            )
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(b2.getvalue())["data"]["disposition_status"], "APPROVED_GROUNDED")


if __name__ == "__main__":
    unittest.main()
