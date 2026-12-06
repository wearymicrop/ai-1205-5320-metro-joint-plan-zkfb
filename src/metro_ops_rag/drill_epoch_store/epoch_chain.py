"""Integer-epoch interval validation and 64-dim action-step indexing."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata

from ..core.metro_wal_db import iso_to_epoch_sec
from .contracts import (
    ActionStepDraft,
    EpochChainAudit,
    EpochPointCheck,
    EpochWindowCollision,
    PlaybookEpochSpec,
)

PROJ_DIM = 64
_STEP_TAG_RE = re.compile(r"^\s*\[S\d+\]\s*")
_INFINITE_EPOCH = 253402300799  # 9999-12-31T23:59:59Z


def epoch_intervals_intersect(
    since_a: int,
    until_a: int | None,
    since_b: int,
    until_b: int | None,
) -> bool:
    """Check whether two half-open epoch intervals [since, until) intersect."""
    end_a = int(until_a) if until_a is not None else _INFINITE_EPOCH
    end_b = int(until_b) if until_b is not None else _INFINITE_EPOCH
    if end_a <= since_a or end_b <= since_b:
        return True
    return since_a < end_b and since_b < end_a


def is_epoch_active_at(query_sec: int, since_sec: int, until_sec: int | None) -> bool:
    """Return True iff since_sec <= query_sec < until_sec."""
    if query_sec < since_sec:
        return False
    if until_sec is not None:
        return query_sec < until_sec
    return True


def _compute_step_tf(step_text: str) -> dict[str, int]:
    norm = unicodedata.normalize("NFKC", step_text).lower()
    tf: dict[str, int] = {}
    for word in re.findall(r"[a-z0-9]+(?:[./_-][a-z0-9]+)*", norm):
        tf[word] = tf.get(word, 0) + 1
        for sub in re.split(r"[-_/]+", word):
            if len(sub) >= 2 and sub != word:
                tf[sub] = tf.get(sub, 0) + 1
    for han_block in re.findall(r"[\u4e00-\u9fff]+", norm):
        if len(han_block) <= 2:
            tf[han_block] = tf.get(han_block, 0) + 1
        else:
            for pos in range(len(han_block) - 1):
                bg = han_block[pos : pos + 2]
                tf[bg] = tf.get(bg, 0) + 1
    return tf


def project_semantic_vector(text: str, dim: int = PROJ_DIM) -> tuple[float, ...]:
    """Deterministic 64-dim signed projection over character shingles and word tokens."""
    norm = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).lower()).strip()
    acc = [0.0] * dim
    if not norm:
        return tuple(acc)
    # Mix character 2-grams and 3-grams via SHA-256 bucket projections
    for width in (2, 3):
        if len(norm) < width:
            continue
        for idx in range(len(norm) - width + 1):
            shingle = norm[idx : idx + width]
            digest = hashlib.sha256(f"{width}:{shingle}".encode("utf-8")).digest()
            slot = digest[0] % dim
            weight = 1.0 if (digest[1] & 1) == 0 else -1.0
            acc[slot] += weight * (1.2 if width == 3 else 0.8)
    mag = math.sqrt(sum(x * x for x in acc))
    if mag > 0.0:
        acc = [round(x / mag, 8) for x in acc]
    return tuple(acc)


def slice_bulletin_steps(epoch_uid: str, raw_bulletin: str) -> list[ActionStepDraft]:
    """Parse numbered bulletin lines preserving exact raw [char_begin, char_finish) offsets."""
    drafts: list[ActionStepDraft] = []
    offset = 0
    ordinal = 1
    for line in raw_bulletin.splitlines(keepends=True):
        line_len = len(line)
        stripped_right = line.rstrip("\r\n ")
        end_pos = offset + len(stripped_right)
        tag_match = _STEP_TAG_RE.match(stripped_right)
        begin_pos = offset + (tag_match.end() if tag_match else 0)
        while begin_pos < end_pos and raw_bulletin[begin_pos].isspace():
            begin_pos += 1
        content = raw_bulletin[begin_pos:end_pos]
        if content:
            drafts.append(
                ActionStepDraft(
                    step_uid=f"{epoch_uid}#S{ordinal:02d}",
                    epoch_uid=epoch_uid,
                    step_ordinal=ordinal,
                    char_begin=begin_pos,
                    char_finish=end_pos,
                    step_content=content,
                    token_tf=_compute_step_tf(content),
                    proj_vec=project_semantic_vector(content),
                )
            )
            ordinal += 1
        offset += line_len
    return drafts


def assert_epoch_window_free(spec: PlaybookEpochSpec, siblings: list[dict[str, object]]) -> tuple[int, int | None]:
    """Verify valid_since < valid_until and zero overlap against non-draft epochs."""
    since_sec = iso_to_epoch_sec(spec.valid_since_utc)
    until_sec = iso_to_epoch_sec(spec.valid_until_utc) if spec.valid_until_utc else None
    if until_sec is not None and until_sec <= since_sec:
        raise EpochWindowCollision(f"Invalid epoch window on {spec.epoch_uid}: valid_until <= valid_since")
    if spec.validity_status == "DRAFT":
        return since_sec, until_sec
    for row in siblings:
        if row["validity_status"] == "DRAFT":
            continue
        if epoch_intervals_intersect(
            since_sec,
            until_sec,
            int(row["valid_since_epoch"]),
            int(row["valid_until_epoch"]) if row["valid_until_epoch"] is not None else None,
        ):
            raise EpochWindowCollision(
                f"Epoch window collision in {spec.plan_code}: {spec.epoch_uid} collides with {row['epoch_uid']}"
            )
    return since_sec, until_sec


def inspect_epoch_chain(plan_code: str, rows: list[dict[str, object]]) -> EpochChainAudit:
    """Audit supersedes_uid links for cycles and interval collisions."""
    by_uid = {str(r["epoch_uid"]): r for r in rows}
    cyclic = False
    for uid in by_uid:
        visited: set[str] = set()
        ptr: str | None = uid
        while ptr:
            if ptr in visited:
                cyclic = True
                break
            visited.add(ptr)
            nxt = by_uid.get(ptr, {}).get("supersedes_uid")
            ptr = str(nxt) if nxt else None
        if cyclic:
            break

    collisions: list[tuple[str, str]] = []
    ordered = sorted(rows, key=lambda r: (int(r["revision_tag"]), str(r["epoch_uid"])))
    for i in range(len(ordered)):
        for j in range(i + 1, len(ordered)):
            ra, rb = ordered[i], ordered[j]
            if ra["validity_status"] == "DRAFT" or rb["validity_status"] == "DRAFT":
                continue
            if epoch_intervals_intersect(
                int(ra["valid_since_epoch"]),
                int(ra["valid_until_epoch"]) if ra["valid_until_epoch"] is not None else None,
                int(rb["valid_since_epoch"]),
                int(rb["valid_until_epoch"]) if rb["valid_until_epoch"] is not None else None,
            ):
                collisions.append((str(ra["epoch_uid"]), str(rb["epoch_uid"])))

    active = tuple(str(r["epoch_uid"]) for r in ordered if r["validity_status"] == "IN_FORCE")
    return EpochChainAudit(
        plan_code=plan_code,
        total_epochs=len(ordered),
        in_force_uids=active,
        cyclic_links=cyclic,
        colliding_pairs=tuple(collisions),
    )


def evaluate_epoch_at_sec(row: dict[str, object], query_epoch_sec: int) -> EpochPointCheck:
    """Evaluate validity status and half-open epoch window at query_epoch_sec."""
    status = str(row["validity_status"])
    within = is_epoch_active_at(
        int(query_epoch_sec),
        int(row["valid_since_epoch"]),
        int(row["valid_until_epoch"]) if row["valid_until_epoch"] is not None else None,
    )
    if status != "IN_FORCE":
        diag = f"STATUS_{status}"
    elif not within:
        diag = "OUTSIDE_DRILL_EPOCH"
    else:
        diag = "IN_FORCE_AT_EPOCH"
    return EpochPointCheck(
        epoch_uid=str(row["epoch_uid"]),
        query_epoch_sec=int(query_epoch_sec),
        active_at_epoch=(status == "IN_FORCE" and within),
        validity_status=status,
        diagnostic_code=diag,
    )
