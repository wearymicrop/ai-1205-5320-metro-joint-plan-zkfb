"""Service facade for metro emergency drill-epoch version chains and CAS transitions."""

from __future__ import annotations

from typing import Any

from ..core.metro_wal_db import MetroWalLedger, iso_to_epoch_sec
from .contracts import EpochChainAudit, EpochPointCheck, PlaybookEpochSpec
from .epoch_chain import (
    assert_epoch_window_free,
    evaluate_epoch_at_sec,
    inspect_epoch_chain,
    slice_bulletin_steps,
)


class DrillEpochStoreService:
    """Manages metro emergency playbook epochs, half-open intervals, and WAL registration."""

    def __init__(self, ledger: MetroWalLedger) -> None:
        self.ledger = ledger

    def register_epoch(self, spec: PlaybookEpochSpec) -> dict[str, Any]:
        siblings = self.ledger.query_epochs(spec.plan_code)
        since_sec, until_sec = assert_epoch_window_free(spec, siblings)
        if spec.supersedes_uid and all(r["epoch_uid"] != spec.supersedes_uid for r in siblings):
            raise ValueError(f"Unknown supersedes_uid {spec.supersedes_uid} for {spec.epoch_uid}")
        steps = slice_bulletin_steps(spec.epoch_uid, spec.raw_bulletin)
        step_dicts = [
            {
                "step_uid": s.step_uid,
                "epoch_uid": s.epoch_uid,
                "step_ordinal": s.step_ordinal,
                "char_begin": s.char_begin,
                "char_finish": s.char_finish,
                "step_content": s.step_content,
                "token_tf": s.token_tf,
                "proj_vec": list(s.proj_vec),
            }
            for s in steps
        ]
        ckpt_id = self.ledger.insert_epoch_and_steps(
            {
                "epoch_uid": spec.epoch_uid,
                "plan_code": spec.plan_code,
                "revision_tag": spec.revision_tag,
                "supersedes_uid": spec.supersedes_uid,
                "validity_status": spec.validity_status,
                "valid_since_epoch": since_sec,
                "valid_until_epoch": until_sec,
                "line_mask_int": spec.line_mask_int,
                "depot_codes_csv": ",".join(spec.depot_codes),
                "headline": spec.headline,
                "raw_bulletin": spec.raw_bulletin,
            },
            step_dicts,
        )
        return {
            "epoch_uid": spec.epoch_uid,
            "plan_code": spec.plan_code,
            "steps_indexed": len(step_dicts),
            "checkpoint_id": ckpt_id,
        }

    def switch_epoch_status(
        self,
        epoch_uid: str,
        expected_cas_generation: int,
        target_status: str,
        valid_until_utc: str | None = None,
        mark_predecessor_superseded: bool = True,
    ) -> dict[str, Any]:
        curr = self.ledger.get_epoch(epoch_uid)
        if curr is None:
            raise ValueError(f"Epoch not found: {epoch_uid}")
        until_sec = iso_to_epoch_sec(valid_until_utc) if valid_until_utc else None
        if target_status == "IN_FORCE":
            siblings = [
                r
                for r in self.ledger.query_epochs(str(curr["plan_code"]))
                if r["epoch_uid"] != epoch_uid and r["epoch_uid"] != curr.get("supersedes_uid")
            ]
            # Verify no overlap against other active epochs
            from .epoch_chain import epoch_intervals_intersect

            eff_until = until_sec if until_sec is not None else curr.get("valid_until_epoch")
            for sib in siblings:
                if sib["validity_status"] == "DRAFT":
                    continue
                if epoch_intervals_intersect(
                    int(curr["valid_since_epoch"]),
                    int(eff_until) if eff_until is not None else None,
                    int(sib["valid_since_epoch"]),
                    int(sib["valid_until_epoch"]) if sib["valid_until_epoch"] is not None else None,
                ):
                    from .contracts import EpochWindowCollision

                    raise EpochWindowCollision(
                        f"Activation of {epoch_uid} collides with {sib['epoch_uid']}"
                    )
        return self.ledger.cas_switch_status(
            epoch_uid=epoch_uid,
            expected_cas_generation=expected_cas_generation,
            target_status=target_status,
            valid_until_epoch=until_sec,
            mark_predecessor_superseded=mark_predecessor_superseded,
        )

    def fetch_epoch(self, epoch_uid: str) -> dict[str, Any] | None:
        return self.ledger.get_epoch(epoch_uid)

    def list_epochs(self, plan_code: str | None = None) -> list[dict[str, Any]]:
        return self.ledger.query_epochs(plan_code)

    def check_at_epoch(self, epoch_uid: str, query_epoch_sec: int) -> EpochPointCheck:
        row = self.ledger.get_epoch(epoch_uid)
        if row is None:
            raise ValueError(f"Unknown epoch_uid: {epoch_uid}")
        return evaluate_epoch_at_sec(row, query_epoch_sec)

    def resolve_in_force_epoch(self, plan_code: str, query_epoch_sec: int) -> dict[str, Any] | None:
        rows = self.ledger.query_epochs(plan_code)
        valid = [r for r in rows if evaluate_epoch_at_sec(r, query_epoch_sec).active_at_epoch]
        if not valid:
            return None
        valid.sort(key=lambda r: int(r["revision_tag"]), reverse=True)
        return valid[0]

    def audit_plan(self, plan_code: str) -> EpochChainAudit:
        return inspect_epoch_chain(plan_code, self.ledger.query_epochs(plan_code))
