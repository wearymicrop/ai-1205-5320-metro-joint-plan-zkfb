"""Dual-channel BM25 + 64-dim projection RRF ranker with stable LogSumExp calibration."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from typing import Any

from .contracts import FetchEngineParams, RankedStepHit

VEC_WIDTH = 64


def logsumexp_max_shift(values: list[float]) -> float:
    """Compute numerically stable log(sum(exp(x))) via max-element shifting."""
    if not values:
        raise ValueError("values cannot be empty")
    peak = max(values)
    if not math.isfinite(peak):
        raise ValueError("non-finite value detected in logits")
    acc = 0.0
    for v in values:
        acc += math.exp(v - peak)
    return peak + math.log(acc)


def temperature_softmax(values: list[float], tau: float = 1.0) -> list[float]:
    """Calibrate logits into finite probabilities summing to 1.0."""
    if not values:
        return []
    if tau <= 0.0:
        raise ValueError("tau must be strictly positive")
    scaled = [float(x) / tau for x in values]
    denom = logsumexp_max_shift(scaled)
    raw_p = [math.exp(x - denom) for x in scaled]
    norm = sum(raw_p)
    return [p / norm for p in raw_p]


def compute_query_projection(query_text: str, dim: int = VEC_WIDTH) -> list[float]:
    """Project query text into 64-dim signed shingle space matching action_steps."""
    norm = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", query_text).lower()).strip()
    vec = [0.0] * dim
    if not norm:
        return vec
    for width in (2, 3):
        if len(norm) < width:
            continue
        for idx in range(len(norm) - width + 1):
            shingle = norm[idx : idx + width]
            digest = hashlib.sha256(f"{width}:{shingle}".encode("utf-8")).digest()
            slot = digest[0] % dim
            weight = 1.0 if (digest[1] & 1) == 0 else -1.0
            vec[slot] += weight * (1.2 if width == 3 else 0.8)
    mag = math.sqrt(sum(v * v for v in vec))
    if mag > 0.0:
        vec = [v / mag for v in vec]
    return vec


def dot_cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    num = sum(x * y for x, y in zip(a, b))
    da = math.sqrt(sum(x * x for x in a))
    db = math.sqrt(sum(y * y for y in b))
    if da == 0.0 or db == 0.0:
        return 0.0
    return max(-1.0, min(1.0, num / (da * db)))


def params_fingerprint(params: FetchEngineParams) -> str:
    """Hash engine hyperparameters for cache invalidation."""
    return hashlib.blake2b(
        json.dumps(
            {
                "engine_tag": params.engine_tag,
                "rrf_smooth_k": params.rrf_smooth_k,
                "bm25_weight": params.bm25_weight,
                "semantic_weight": params.semantic_weight,
                "okapi_k1": params.okapi_k1,
                "okapi_b": params.okapi_b,
                "calibration_tau": params.calibration_tau,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8"),
        digest_size=16,
    ).hexdigest()


def make_fetch_cache_digest(
    scope_digest: str,
    manifest_digest: str,
    params_digest: str,
    search_tokens: tuple[str, ...],
    query_epoch_sec: int,
    limit: int,
) -> str:
    """Bind cache digest to ACL bitmask scope, epoch manifest, and hyperparameters."""
    return hashlib.sha256(
        json.dumps(
            {
                "scope": scope_digest,
                "manifest": manifest_digest,
                "params": params_digest,
                "tokens": list(search_tokens),
                "epoch": int(query_epoch_sec),
                "limit": int(limit),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def dual_channel_rrf_rank(
    query_text: str,
    search_tokens: tuple[str, ...],
    in_force_steps: list[dict[str, Any]],
    params: FetchEngineParams,
    limit: int,
) -> list[RankedStepHit]:
    """Rank pre-filtered steps via Okapi BM25 + 64-dim cosine RRF."""
    if not in_force_steps or limit <= 0:
        return []

    # Sort deterministically by step_uid prior to IDF/avg_len to preserve permutation invariance.
    ordered_steps = sorted(in_force_steps, key=lambda s: str(s["step_uid"]))
    total_docs = len(ordered_steps)
    lengths = [max(1, sum(int(v) for v in st["token_tf"].values())) for st in ordered_steps]
    mean_len = sum(lengths) / total_docs

    uniq_tokens = sorted(set(search_tokens))
    doc_freq = {
        tok: sum(1 for st in ordered_steps if int(st["token_tf"].get(tok, 0)) > 0)
        for tok in uniq_tokens
    }
    q_proj = compute_query_projection(query_text)

    bm25_map: dict[str, float] = {}
    sem_map: dict[str, float] = {}
    for st, dl in zip(ordered_steps, lengths):
        uid = str(st["step_uid"])
        tf_table = st["token_tf"]
        bm25 = 0.0
        for tok in uniq_tokens:
            tf = int(tf_table.get(tok, 0))
            if tf <= 0:
                continue
            df = doc_freq[tok]
            idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
            norm_tf = tf * (params.okapi_k1 + 1.0) / (
                tf + params.okapi_k1 * (1.0 - params.okapi_b + params.okapi_b * (dl / mean_len))
            )
            bm25 += idf * norm_tf
        bm25_map[uid] = round(bm25, 8)
        sem_map[uid] = round(dot_cosine(q_proj, list(st["proj_vec"])), 8)

    bm25_ranked = sorted(ordered_steps, key=lambda s: (-bm25_map[str(s["step_uid"])], str(s["step_uid"])))
    sem_ranked = sorted(ordered_steps, key=lambda s: (-sem_map[str(s["step_uid"])], str(s["step_uid"])))

    rank_lex = {str(s["step_uid"]): idx + 1 for idx, s in enumerate(bm25_ranked)}
    rank_sem = {str(s["step_uid"]): idx + 1 for idx, s in enumerate(sem_ranked)}

    rrf_map: dict[str, float] = {}
    for st in ordered_steps:
        uid = str(st["step_uid"])
        score = (
            params.bm25_weight / (params.rrf_smooth_k + rank_lex[uid])
            + params.semantic_weight / (params.rrf_smooth_k + rank_sem[uid])
        )
        rrf_map[uid] = round(score, 10)

    winners = sorted(ordered_steps, key=lambda s: (-rrf_map[str(s["step_uid"])], str(s["step_uid"])))[:limit]
    logits = [rrf_map[str(s["step_uid"])] * 100.0 for s in winners]
    weights = temperature_softmax(logits, tau=params.calibration_tau)

    out: list[RankedStepHit] = []
    for st, prob in zip(winners, weights):
        uid = str(st["step_uid"])
        out.append(
            RankedStepHit(
                step_uid=uid,
                epoch_uid=str(st["epoch_uid"]),
                plan_code=str(st["plan_code"]),
                step_ordinal=int(st["step_ordinal"]),
                line_mask_int=int(st["line_mask_int"]),
                depot_codes_csv=str(st["depot_codes_csv"]),
                char_begin=int(st["char_begin"]),
                char_finish=int(st["char_finish"]),
                step_content=str(st["step_content"]),
                bm25_val=bm25_map[uid],
                semantic_cos=sem_map[uid],
                rrf_fused=rrf_map[uid],
                prob_weight=round(prob, 8),
            )
        )
    return out
