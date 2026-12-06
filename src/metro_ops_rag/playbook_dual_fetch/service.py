"""Service facade orchestrating bitmask ACL gate, superseded ban, and dual RRF fetch."""

from __future__ import annotations

from collections import OrderedDict

from ..core.metro_wal_db import MetroWalLedger
from ..incident_turn_parse.contracts import ParsedIncidentTurn
from ..line_scope_acl_gate.contracts import DispatcherBadge
from ..line_scope_acl_gate.service import LineScopeAclGateService
from ..superseded_plan_ban.service import SupersededPlanBanService
from .contracts import DualFetchQuery, FetchEngineParams, PlaybookFetchResult
from .dual_ranker import (
    dual_channel_rrf_rank,
    make_fetch_cache_digest,
    params_fingerprint,
)


class PlaybookDualFetchService:
    """Executes ACL-bitmask and epoch-gated hybrid emergency playbook retrieval."""

    def __init__(
        self,
        ledger: MetroWalLedger,
        acl_gate: LineScopeAclGateService,
        ban_service: SupersededPlanBanService,
        params: FetchEngineParams | None = None,
    ) -> None:
        self.ledger = ledger
        self.acl_gate = acl_gate
        self.ban_service = ban_service
        self.params = params or FetchEngineParams()
        self._lru: OrderedDict[str, PlaybookFetchResult] = OrderedDict()

    def purge_cache(self) -> None:
        self._lru.clear()

    def fetch(self, query: DualFetchQuery) -> PlaybookFetchResult:
        token = self.acl_gate.compile_token(query.badge, query.query_epoch_sec)
        manifest_digest = self.ledger.manifest_digest()
        params_digest = params_fingerprint(self.params)
        limit = query.limit if query.limit > 0 else self.params.default_limit
        cache_digest = make_fetch_cache_digest(
            scope_digest=token.scope_digest,
            manifest_digest=manifest_digest,
            params_digest=params_digest,
            search_tokens=query.search_tokens,
            query_epoch_sec=query.query_epoch_sec,
            limit=limit,
        )

        hit_entry = self._lru.get(cache_digest)
        if hit_entry is not None:
            self._lru.move_to_end(cache_digest)
            return PlaybookFetchResult(
                cache_digest=hit_entry.cache_digest,
                from_cache=True,
                scope_digest=hit_entry.scope_digest,
                manifest_digest=hit_entry.manifest_digest,
                params_digest=hit_entry.params_digest,
                query_epoch_sec=hit_entry.query_epoch_sec,
                scoped_step_count=hit_entry.scoped_step_count,
                in_force_step_count=hit_entry.in_force_step_count,
                ranked_hits=hit_entry.ranked_hits,
                banned_notices=hit_entry.banned_notices,
            )

        # 1) Bitmask + depot ACL pre-filter BEFORE any scoring/ranking.
        mask_candidates = self.ledger.query_steps_by_bitmask(token.effective_line_mask)
        scoped_steps, _ = self.acl_gate.gate_steps(
            query.badge,
            mask_candidates,
            query.query_epoch_sec,
        )

        # 2) Point-in-time superseded/revoked ban filter BEFORE ranking.
        in_force_steps, ban_report = self.ban_service.filter_in_force_steps(
            scoped_steps,
            query.query_epoch_sec,
        )

        # 3) Dual BM25 + 64-dim projection RRF fusion.
        ranked = dual_channel_rrf_rank(
            query_text=query.query_text,
            search_tokens=query.search_tokens,
            in_force_steps=in_force_steps,
            params=self.params,
            limit=limit,
        )

        result = PlaybookFetchResult(
            cache_digest=cache_digest,
            from_cache=False,
            scope_digest=token.scope_digest,
            manifest_digest=manifest_digest,
            params_digest=params_digest,
            query_epoch_sec=query.query_epoch_sec,
            scoped_step_count=len(scoped_steps),
            in_force_step_count=len(in_force_steps),
            ranked_hits=tuple(ranked),
            banned_notices=ban_report.banned_notices,
        )
        self._lru[cache_digest] = result
        while len(self._lru) > self.params.lru_capacity:
            self._lru.popitem(last=False)
        return result

    def fetch_batch(
        self,
        turns: list[ParsedIncidentTurn],
        badge: DispatcherBadge,
        query_epoch_sec: int,
        limit: int = 5,
    ) -> list[PlaybookFetchResult]:
        """Batch retrieval guaranteeing strict per-turn score and rank invariance."""
        return [
            self.fetch(
                DualFetchQuery(
                    query_text=t.expanded_query,
                    search_tokens=t.search_tokens,
                    badge=badge,
                    query_epoch_sec=query_epoch_sec,
                    limit=limit,
                )
            )
            for t in turns
        ]
