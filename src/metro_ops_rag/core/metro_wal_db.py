"""SQLite WAL storage engine using integer UTC epochs and bitmask ACL columns."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class MetroWalError(Exception):
    """Base error raised by metro WAL database operations."""


class EpochCasConflictError(MetroWalError):
    """Raised when optimistic cas_generation check fails on emergency_epochs."""


def iso_to_epoch_sec(ts_value: str | int) -> int:
    """Convert ISO-8601 UTC timestamp string or integer into integer UTC epoch seconds."""
    if isinstance(ts_value, int):
        return ts_value
    text = ts_value.strip()
    if text.isdigit():
        return int(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.astimezone(timezone.utc).timestamp())


def sha256_canonical(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


_DDL_STATEMENTS = """
CREATE TABLE IF NOT EXISTS emergency_epochs (
    epoch_uid TEXT PRIMARY KEY,
    plan_code TEXT NOT NULL,
    revision_tag INTEGER NOT NULL,
    supersedes_uid TEXT,
    validity_status TEXT NOT NULL,
    valid_since_epoch INTEGER NOT NULL,
    valid_until_epoch INTEGER,
    line_mask_int INTEGER NOT NULL,
    depot_codes_csv TEXT NOT NULL,
    cas_generation INTEGER NOT NULL DEFAULT 1,
    headline TEXT NOT NULL,
    raw_bulletin TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_epochs_plan_status
    ON emergency_epochs (plan_code, validity_status);

CREATE INDEX IF NOT EXISTS idx_epochs_mask
    ON emergency_epochs (line_mask_int, valid_since_epoch);

CREATE TABLE IF NOT EXISTS action_steps (
    step_uid TEXT PRIMARY KEY,
    epoch_uid TEXT NOT NULL,
    step_ordinal INTEGER NOT NULL,
    char_begin INTEGER NOT NULL,
    char_finish INTEGER NOT NULL,
    step_content TEXT NOT NULL,
    token_tf_json TEXT NOT NULL,
    proj_vec_json TEXT NOT NULL,
    FOREIGN KEY (epoch_uid) REFERENCES emergency_epochs (epoch_uid) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_steps_epoch
    ON action_steps (epoch_uid, step_ordinal);

CREATE TABLE IF NOT EXISTS dispatch_journals (
    journal_uid TEXT PRIMARY KEY,
    incident_thread TEXT NOT NULL,
    turn_seq INTEGER NOT NULL,
    dispatcher_badge TEXT NOT NULL,
    query_epoch_sec INTEGER NOT NULL,
    authorized_mask INTEGER NOT NULL,
    disposition_status TEXT NOT NULL,
    journal_payload TEXT NOT NULL,
    created_epoch INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_checkpoints (
    ckpt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_name TEXT NOT NULL,
    ref_uid TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    ts_epoch INTEGER NOT NULL
);
"""


class MetroWalLedger:
    """Thread-safe SQLite WAL backend for metro emergency playbooks and dispatch logs."""

    def __init__(self, sqlite_file: str | Path) -> None:
        self._db_file = Path(sqlite_file)
        self._db_file.parent.mkdir(parents=True, exist_ok=True)
        self._rw_guard = threading.RLock()
        self._bootstrap_tables()

    def _open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_file), timeout=20.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _bootstrap_tables(self) -> None:
        with self._rw_guard:
            conn = self._open_conn()
            try:
                conn.executescript(_DDL_STATEMENTS)
            finally:
                conn.close()

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        with self._rw_guard:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    @contextmanager
    def read_view(self) -> Iterator[sqlite3.Connection]:
        with self._rw_guard:
            conn = self._open_conn()
            try:
                yield conn
            finally:
                conn.close()

    def _record_ckpt(
        self,
        conn: sqlite3.Connection,
        topic_name: str,
        ref_uid: str,
        detail: dict[str, Any],
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO ledger_checkpoints (topic_name, ref_uid, detail_json, ts_epoch)
            VALUES (?, ?, ?, ?)
            """,
            (topic_name, ref_uid, json.dumps(detail, ensure_ascii=False, sort_keys=True), int(time.time())),
        )
        return int(cur.lastrowid)

    def insert_epoch_and_steps(
        self,
        epoch_row: dict[str, Any],
        step_rows: list[dict[str, Any]],
    ) -> int:
        """Persist an emergency playbook epoch and its extracted action steps atomically."""
        payload_hash = sha256_canonical(
            {
                "epoch_uid": epoch_row["epoch_uid"],
                "plan_code": epoch_row["plan_code"],
                "revision_tag": epoch_row["revision_tag"],
                "valid_since_epoch": epoch_row["valid_since_epoch"],
                "valid_until_epoch": epoch_row.get("valid_until_epoch"),
                "line_mask_int": epoch_row["line_mask_int"],
                "depot_codes_csv": epoch_row["depot_codes_csv"],
                "raw_bulletin": epoch_row["raw_bulletin"],
            }
        )
        with self.write_tx() as conn:
            dup = conn.execute(
                "SELECT 1 FROM emergency_epochs WHERE epoch_uid = ?",
                (epoch_row["epoch_uid"],),
            ).fetchone()
            if dup is not None:
                raise MetroWalError(f"Duplicate epoch_uid: {epoch_row['epoch_uid']}")
            conn.execute(
                """
                INSERT INTO emergency_epochs (
                    epoch_uid, plan_code, revision_tag, supersedes_uid, validity_status,
                    valid_since_epoch, valid_until_epoch, line_mask_int, depot_codes_csv,
                    cas_generation, headline, raw_bulletin, payload_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    epoch_row["epoch_uid"],
                    epoch_row["plan_code"],
                    int(epoch_row["revision_tag"]),
                    epoch_row.get("supersedes_uid"),
                    epoch_row["validity_status"],
                    int(epoch_row["valid_since_epoch"]),
                    int(epoch_row["valid_until_epoch"]) if epoch_row.get("valid_until_epoch") is not None else None,
                    int(epoch_row["line_mask_int"]),
                    epoch_row["depot_codes_csv"],
                    int(epoch_row.get("cas_generation", 1)),
                    epoch_row["headline"],
                    epoch_row["raw_bulletin"],
                    payload_hash,
                ),
            )
            for step in step_rows:
                conn.execute(
                    """
                    INSERT INTO action_steps (
                        step_uid, epoch_uid, step_ordinal, char_begin, char_finish,
                        step_content, token_tf_json, proj_vec_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        step["step_uid"],
                        epoch_row["epoch_uid"],
                        int(step["step_ordinal"]),
                        int(step["char_begin"]),
                        int(step["char_finish"]),
                        step["step_content"],
                        json.dumps(step["token_tf"], ensure_ascii=False, sort_keys=True),
                        json.dumps(step["proj_vec"]),
                    ),
                )
            return self._record_ckpt(
                conn,
                "EPOCH_REGISTERED",
                epoch_row["epoch_uid"],
                {
                    "plan_code": epoch_row["plan_code"],
                    "status": epoch_row["validity_status"],
                    "line_mask_int": int(epoch_row["line_mask_int"]),
                    "step_count": len(step_rows),
                },
            )

    def cas_switch_status(
        self,
        epoch_uid: str,
        expected_cas_generation: int,
        target_status: str,
        valid_until_epoch: int | None = None,
        mark_predecessor_superseded: bool = True,
    ) -> dict[str, Any]:
        """Atomically advance emergency epoch validity using CAS cas_generation."""
        with self.write_tx() as conn:
            curr = conn.execute(
                "SELECT * FROM emergency_epochs WHERE epoch_uid = ?",
                (epoch_uid,),
            ).fetchone()
            if curr is None:
                raise MetroWalError(f"Unknown epoch_uid: {epoch_uid}")
            if int(curr["cas_generation"]) != int(expected_cas_generation):
                raise EpochCasConflictError(
                    f"CAS generation mismatch on {epoch_uid}: "
                    f"expected={expected_cas_generation}, actual={curr['cas_generation']}"
                )
            cur = conn.execute(
                """
                UPDATE emergency_epochs
                SET validity_status = ?,
                    valid_until_epoch = COALESCE(?, valid_until_epoch),
                    cas_generation = cas_generation + 1
                WHERE epoch_uid = ? AND cas_generation = ?
                """,
                (target_status, valid_until_epoch, epoch_uid, int(expected_cas_generation)),
            )
            if cur.rowcount == 0:
                raise EpochCasConflictError(f"Lost CAS race updating {epoch_uid}")
            pred_uid = curr["supersedes_uid"]
            if mark_predecessor_superseded and target_status == "IN_FORCE" and pred_uid:
                conn.execute(
                    """
                    UPDATE emergency_epochs
                    SET validity_status = 'SUPERSEDED',
                        valid_until_epoch = COALESCE(valid_until_epoch, ?),
                        cas_generation = cas_generation + 1
                    WHERE epoch_uid = ? AND validity_status = 'IN_FORCE'
                    """,
                    (int(curr["valid_since_epoch"]), pred_uid),
                )
            self._record_ckpt(
                conn,
                "EPOCH_STATUS_CHANGED",
                epoch_uid,
                {
                    "previous_status": curr["validity_status"],
                    "target_status": target_status,
                    "new_cas_generation": int(expected_cas_generation) + 1,
                },
            )
            after = conn.execute("SELECT * FROM emergency_epochs WHERE epoch_uid = ?", (epoch_uid,)).fetchone()
            return dict(after)

    def get_epoch(self, epoch_uid: str) -> dict[str, Any] | None:
        with self.read_view() as conn:
            row = conn.execute("SELECT * FROM emergency_epochs WHERE epoch_uid = ?", (epoch_uid,)).fetchone()
            return dict(row) if row is not None else None

    def query_epochs(self, plan_code: str | None = None) -> list[dict[str, Any]]:
        with self.read_view() as conn:
            if plan_code:
                rows = conn.execute(
                    "SELECT * FROM emergency_epochs WHERE plan_code = ? ORDER BY revision_tag ASC, epoch_uid ASC",
                    (plan_code,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM emergency_epochs ORDER BY plan_code ASC, revision_tag ASC, epoch_uid ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def query_steps_by_bitmask(self, dispatcher_line_mask: int) -> list[dict[str, Any]]:
        """SQL-level bitmask ACL pre-filter BEFORE retrieval scoring."""
        if dispatcher_line_mask <= 0:
            return []
        sql = """
            SELECT
                s.step_uid, s.epoch_uid, s.step_ordinal, s.char_begin, s.char_finish,
                s.step_content, s.token_tf_json, s.proj_vec_json,
                e.plan_code, e.revision_tag, e.validity_status,
                e.valid_since_epoch, e.valid_until_epoch,
                e.line_mask_int, e.depot_codes_csv, e.headline
            FROM action_steps s
            JOIN emergency_epochs e ON s.epoch_uid = e.epoch_uid
            WHERE (e.line_mask_int & ?) != 0
            ORDER BY s.step_uid ASC
        """
        with self.read_view() as conn:
            rows = conn.execute(sql, (int(dispatcher_line_mask),)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["token_tf"] = json.loads(d.pop("token_tf_json"))
                d["proj_vec"] = json.loads(d.pop("proj_vec_json"))
                out.append(d)
            return out

    def query_all_steps(self) -> list[dict[str, Any]]:
        sql = """
            SELECT
                s.step_uid, s.epoch_uid, s.step_ordinal, s.char_begin, s.char_finish,
                s.step_content, s.token_tf_json, s.proj_vec_json,
                e.plan_code, e.revision_tag, e.validity_status,
                e.valid_since_epoch, e.valid_until_epoch,
                e.line_mask_int, e.depot_codes_csv, e.headline
            FROM action_steps s
            JOIN emergency_epochs e ON s.epoch_uid = e.epoch_uid
            ORDER BY s.step_uid ASC
        """
        with self.read_view() as conn:
            rows = conn.execute(sql).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["token_tf"] = json.loads(d.pop("token_tf_json"))
                d["proj_vec"] = json.loads(d.pop("proj_vec_json"))
                out.append(d)
            return out

    def manifest_digest(self) -> str:
        """Compute deterministic SHA-256 digest over epoch status, ACL masks, and CAS generations."""
        with self.read_view() as conn:
            rows = conn.execute(
                """
                SELECT epoch_uid, validity_status, valid_since_epoch, valid_until_epoch,
                       line_mask_int, depot_codes_csv, cas_generation, payload_sha256
                FROM emergency_epochs
                ORDER BY epoch_uid ASC
                """
            ).fetchall()
            return sha256_canonical([dict(r) for r in rows])

    def write_dispatch_journal(self, entry: dict[str, Any]) -> int:
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO dispatch_journals (
                    journal_uid, incident_thread, turn_seq, dispatcher_badge,
                    query_epoch_sec, authorized_mask, disposition_status,
                    journal_payload, created_epoch
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["journal_uid"],
                    entry["incident_thread"],
                    int(entry["turn_seq"]),
                    entry["dispatcher_badge"],
                    int(entry["query_epoch_sec"]),
                    int(entry["authorized_mask"]),
                    entry["disposition_status"],
                    json.dumps(entry["payload"], ensure_ascii=False, sort_keys=True),
                    int(time.time()),
                ),
            )
            return self._record_ckpt(
                conn,
                "DISPATCH_JOURNAL_WRITTEN",
                entry["journal_uid"],
                {
                    "incident_thread": entry["incident_thread"],
                    "disposition_status": entry["disposition_status"],
                },
            )

    def load_dispatch_journal(self, journal_uid: str) -> dict[str, Any] | None:
        with self.read_view() as conn:
            row = conn.execute(
                "SELECT * FROM dispatch_journals WHERE journal_uid = ?",
                (journal_uid,),
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            item["payload"] = json.loads(item.pop("journal_payload"))
            return item

    def list_checkpoints(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.read_view() as conn:
            rows = conn.execute(
                "SELECT * FROM ledger_checkpoints ORDER BY ckpt_id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["detail"] = json.loads(d.pop("detail_json"))
                out.append(d)
            return out
