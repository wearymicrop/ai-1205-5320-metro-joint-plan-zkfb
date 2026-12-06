"""Bitmask-gated BM25 + semantic projection RRF playbook fetcher subpackage."""

from .contracts import (
    DualFetchQuery,
    FetchEngineParams,
    PlaybookFetchResult,
    RankedStepHit,
)
from .service import PlaybookDualFetchService

__all__ = [
    "DualFetchQuery",
    "FetchEngineParams",
    "PlaybookFetchResult",
    "RankedStepHit",
    "PlaybookDualFetchService",
]
