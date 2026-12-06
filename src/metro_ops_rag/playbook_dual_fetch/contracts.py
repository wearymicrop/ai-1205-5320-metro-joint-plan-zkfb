"""Public contracts for metro emergency playbook dual-channel retrieval."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..line_scope_acl_gate.contracts import DispatcherBadge
from ..superseded_plan_ban.contracts import BannedPlanNotice


@dataclass(frozen=True)
class FetchEngineParams:
    """Hyperparameters for dual BM25 + semantic projection RRF retrieval."""

    engine_tag: str = "metro-ops-rag-v2"
    rrf_smooth_k: int = 45
    bm25_weight: float = 0.55
    semantic_weight: float = 0.45
    okapi_k1: float = 1.2
    okapi_b: float = 0.7
    calibration_tau: float = 0.72
    default_limit: int = 5
    lru_capacity: int = 192


@dataclass(frozen=True)
class DualFetchQuery:
    """Bitmask-bound and epoch-bound search query for emergency action steps."""

    query_text: str
    search_tokens: tuple[str, ...]
    badge: DispatcherBadge
    query_epoch_sec: int
    limit: int = 5


@dataclass(frozen=True)
class RankedStepHit:
    """Retrieved in-force emergency action step with BM25, semantic, and RRF scores."""

    step_uid: str
    epoch_uid: str
    plan_code: str
    step_ordinal: int
    line_mask_int: int
    depot_codes_csv: str
    char_begin: int
    char_finish: int
    step_content: str
    bm25_val: float
    semantic_cos: float
    rrf_fused: float
    prob_weight: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_uid": self.step_uid,
            "epoch_uid": self.epoch_uid,
            "plan_code": self.plan_code,
            "step_ordinal": self.step_ordinal,
            "line_mask_int": self.line_mask_int,
            "depot_codes_csv": self.depot_codes_csv,
            "char_begin": self.char_begin,
            "char_finish": self.char_finish,
            "step_content": self.step_content,
            "bm25_val": self.bm25_val,
            "semantic_cos": self.semantic_cos,
            "rrf_fused": self.rrf_fused,
            "prob_weight": self.prob_weight,
        }


@dataclass(frozen=True)
class PlaybookFetchResult:
    """Complete dual-fetch result with digest provenance and banned-epoch notices."""

    cache_digest: str
    from_cache: bool
    scope_digest: str
    manifest_digest: str
    params_digest: str
    query_epoch_sec: int
    scoped_step_count: int
    in_force_step_count: int
    ranked_hits: tuple[RankedStepHit, ...] = field(default_factory=tuple)
    banned_notices: tuple[BannedPlanNotice, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cache_digest": self.cache_digest,
            "from_cache": self.from_cache,
            "scope_digest": self.scope_digest,
            "manifest_digest": self.manifest_digest,
            "params_digest": self.params_digest,
            "query_epoch_sec": self.query_epoch_sec,
            "scoped_step_count": self.scoped_step_count,
            "in_force_step_count": self.in_force_step_count,
            "ranked_hits": [h.as_dict() for h in self.ranked_hits],
            "banned_notices": [n.as_dict() for n in self.banned_notices],
        }
