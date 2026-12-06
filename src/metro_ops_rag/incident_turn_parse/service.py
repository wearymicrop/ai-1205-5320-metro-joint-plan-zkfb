"""Service facade for metro incident multi-turn parsing."""

from __future__ import annotations

from .contracts import ParsedIncidentTurn, ThreadUtterance
from .slot_fsm import (
    build_search_tokens,
    extract_incident_slots,
    fsm_extract_raw_spans,
    parse_incident_thread_turn,
)


class IncidentTurnParseService:
    """Parses emergency dispatcher follow-up utterances and preserves raw Unicode spans."""

    def parse_turn(
        self,
        incident_thread: str,
        turn_seq: int,
        utterance: str,
        prior_turns: list[ThreadUtterance] | None = None,
    ) -> ParsedIncidentTurn:
        return parse_incident_thread_turn(
            incident_thread=incident_thread,
            turn_seq=turn_seq,
            utterance=utterance,
            prior_turns=prior_turns or [],
        )

    def verify_raw_spans(self, utterance: str) -> list[dict[str, object]]:
        return [
            {
                "char_begin": sp.char_begin,
                "char_finish": sp.char_finish,
                "original_slice": sp.original_slice,
                "folded_atom": sp.folded_atom,
                "exact_slice_ok": utterance[sp.char_begin : sp.char_finish] == sp.original_slice,
            }
            for sp in fsm_extract_raw_spans(utterance)
        ]

    def extract_slots(self, text: str) -> dict[str, str]:
        return extract_incident_slots(text)

    def tokenize_query(self, text: str) -> list[str]:
        return build_search_tokens(text)
