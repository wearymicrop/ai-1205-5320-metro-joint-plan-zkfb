"""Unit tests for playbook_dual_fetch subpackage."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from metro_ops_rag.core.metro_wal_db import MetroWalLedger, iso_to_epoch_sec
from metro_ops_rag.drill_epoch_store import DrillEpochStoreService, PlaybookEpochSpec
from metro_ops_rag.incident_turn_parse import IncidentTurnParseService
from metro_ops_rag.line_scope_acl_gate import DispatcherBadge, LineScopeAclGateService
from metro_ops_rag.playbook_dual_fetch import (
    DualFetchQuery,
    FetchEngineParams,
    PlaybookDualFetchService,
)
from metro_ops_rag.playbook_dual_fetch.dual_ranker import (
    dual_channel_rrf_rank,
    logsumexp_max_shift,
    temperature_softmax,
)
from metro_ops_rag.superseded_plan_ban import SupersededPlanBanService


class TestPlaybookDualFetch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ledger = MetroWalLedger(Path(self.tmpdir.name) / "fetch.sqlite")
        self.parser = IncidentTurnParseService()
        self.acl = LineScopeAclGateService()
        self.epochs = DrillEpochStoreService(self.ledger)
        self.ban = SupersededPlanBanService(self.epochs)
        self.fetcher = PlaybookDualFetchService(self.ledger, self.acl, self.ban)

        self.epochs.register_epoch(
            PlaybookEpochSpec(
                epoch_uid="EP-L1-A",
                plan_code="EM-L1",
                revision_tag=1,
                supersedes_uid=None,
                validity_status="IN_FORCE",
                valid_since_utc="2026-01-01T00:00:00Z",
                valid_until_utc=None,
                line_mask_int=1,
                depot_codes=("DEPOT_WEST", "OCC_CENTRAL"),
                headline="L1 ATP",
                raw_bulletin="[S1] 区间列车车载ATP失联限速25km/h以RM模式运行。",
            )
        )
        self.epochs.register_epoch(
            PlaybookEpochSpec(
                epoch_uid="EP-L4-A",
                plan_code="EM-L4",
                revision_tag=1,
                supersedes_uid=None,
                validity_status="IN_FORCE",
                valid_since_utc="2026-01-01T00:00:00Z",
                valid_until_utc=None,
                line_mask_int=4,
                depot_codes=("DEPOT_NORTH", "OCC_CENTRAL"),
                headline="L4 Flood",
                raw_bulletin="[S1] 站外积水漫过防淹警戒线10cm时安装防汛挡水板。",
            )
        )
        self.epochs.register_epoch(
            PlaybookEpochSpec(
                epoch_uid="EP-L4-OLD",
                plan_code="EM-L4-HIST",
                revision_tag=1,
                supersedes_uid=None,
                validity_status="REVOKED",
                valid_since_utc="2024-01-01T00:00:00Z",
                valid_until_utc="2025-12-01T00:00:00Z",
                line_mask_int=4,
                depot_codes=("DEPOT_NORTH", "OCC_CENTRAL"),
                headline="L4 Old",
                raw_bulletin="[S1] 站外积水无需安装挡水板。",
            )
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_logsumexp_and_softmax_extreme_logits(self) -> None:
        # ±500 logits must stay finite and temperature_softmax must sum to 1.0.
        logits = [500.0, 498.5, -500.0]
        lse = logsumexp_max_shift(logits)
        self.assertTrue(math.isfinite(lse))
        probs = temperature_softmax(logits, tau=0.8)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

    def test_bitmask_prefilter_blocks_cross_line_leakage(self) -> None:
        # L4 dispatcher querying L1 ATP terms must receive only L4 steps.
        badge = DispatcherBadge("DISP-L4", "L4", line_mask_int=4, allowed_depots=("DEPOT_NORTH", "OCC_CENTRAL"))
        parsed = self.parser.parse_turn("INC-1", 1, "车载ATP失联限速25km/h和防汛挡水板")
        res = self.fetcher.fetch(
            DualFetchQuery(
                query_text=parsed.expanded_query,
                search_tokens=parsed.search_tokens,
                badge=badge,
                query_epoch_sec=iso_to_epoch_sec("2026-07-10T00:00:00Z"),
                limit=1,
            )
        )
        self.assertEqual(len(res.ranked_hits), 1)
        self.assertEqual(res.ranked_hits[0].epoch_uid, "EP-L4-A")
        self.assertEqual(res.ranked_hits[0].line_mask_int, 4)

    def test_dual_rrf_combines_bm25_and_semantic_projection(self) -> None:
        # Dual RRF normalizes lexical + semantic ranks without raw-scale dominance.
        steps = [s for s in self.ledger.query_all_steps() if s["validity_status"] == "IN_FORCE"]
        parsed = self.parser.parse_turn("INC-1", 1, "站外积水防汛挡水板")
        hits = dual_channel_rrf_rank(
            parsed.expanded_query, parsed.search_tokens, steps, FetchEngineParams(), limit=2
        )
        self.assertEqual(hits[0].epoch_uid, "EP-L4-A")
        self.assertGreater(hits[0].rrf_fused, hits[1].rrf_fused)
        self.assertAlmostEqual(sum(h.prob_weight for h in hits), 1.0, places=6)

    def test_batch_and_input_order_invariance(self) -> None:
        # Reversed step list and batch vs single fetch must yield identical probabilities and order.
        steps = [s for s in self.ledger.query_all_steps() if s["validity_status"] == "IN_FORCE"]
        parsed = self.parser.parse_turn("INC-1", 1, "车载ATP失联")
        r_fwd = dual_channel_rrf_rank(parsed.expanded_query, parsed.search_tokens, steps, FetchEngineParams(), 2)
        r_rev = dual_channel_rrf_rank(
            parsed.expanded_query, parsed.search_tokens, list(reversed(steps)), FetchEngineParams(), 2
        )
        self.assertEqual([h.step_uid for h in r_fwd], [h.step_uid for h in r_rev])
        for a, b in zip(r_fwd, r_rev):
            self.assertAlmostEqual(a.prob_weight, b.prob_weight, places=7)

        badge = DispatcherBadge("DISP-OCC", "CHIEF", line_mask_int=31, allowed_depots=("OCC_CENTRAL",))
        t2 = self.parser.parse_turn("INC-2", 1, "站外积水")
        q_sec = iso_to_epoch_sec("2026-07-10T00:00:00Z")
        single = self.fetcher.fetch(DualFetchQuery(parsed.expanded_query, parsed.search_tokens, badge, q_sec, 2))
        batch = self.fetcher.fetch_batch([parsed, t2], badge, q_sec, limit=2)
        self.assertEqual([h.step_uid for h in single.ranked_hits], [h.step_uid for h in batch[0].ranked_hits])

    def test_cache_digest_invalidated_on_epoch_revoke_and_param_edit(self) -> None:
        # Revoking an epoch or changing RRF params mutates digest and invalidates cache.
        badge = DispatcherBadge("DISP-OCC", "CHIEF", line_mask_int=31, allowed_depots=("OCC_CENTRAL",))
        parsed = self.parser.parse_turn("INC-1", 1, "车载ATP失联")
        q_sec = iso_to_epoch_sec("2026-07-10T00:00:00Z")
        q = DualFetchQuery(parsed.expanded_query, parsed.search_tokens, badge, q_sec, 3)

        r1 = self.fetcher.fetch(q)
        r2 = self.fetcher.fetch(q)
        self.assertFalse(r1.from_cache)
        self.assertTrue(r2.from_cache)

        self.epochs.switch_epoch_status("EP-L1-A", expected_cas_generation=1, target_status="REVOKED")
        r3 = self.fetcher.fetch(q)
        self.assertFalse(r3.from_cache)
        self.assertNotEqual(r1.manifest_digest, r3.manifest_digest)
        self.assertTrue(all(h.epoch_uid != "EP-L1-A" for h in r3.ranked_hits))

        other = PlaybookDualFetchService(
            self.ledger, self.acl, self.ban, params=FetchEngineParams(rrf_smooth_k=20)
        )
        r4 = other.fetch(q)
        self.assertNotEqual(r3.params_digest, r4.params_digest)

    def test_revoked_epoch_surfaces_in_banned_notices(self) -> None:
        badge = DispatcherBadge("DISP-L4", "L4", line_mask_int=4, allowed_depots=("DEPOT_NORTH", "OCC_CENTRAL"))
        parsed = self.parser.parse_turn("INC-1", 1, "站外积水")
        res = self.fetcher.fetch(
            DualFetchQuery(
                parsed.expanded_query, parsed.search_tokens, badge, iso_to_epoch_sec("2026-07-10T00:00:00Z"), 3
            )
        )
        self.assertIn("EP-L4-OLD", {n.epoch_uid for n in res.banned_notices})


if __name__ == "__main__":
    unittest.main()
