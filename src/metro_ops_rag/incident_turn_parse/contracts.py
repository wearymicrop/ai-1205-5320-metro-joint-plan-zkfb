"""Public contracts for metro dispatcher multi-turn incident parsing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ThreadUtterance:
    """Prior turn utterance within an emergency incident dispatch thread."""

    turn_seq: int
    utterance: str
    line_tag: str = ""


@dataclass(frozen=True)
class RawLexemeSpan:
    """Exact raw character span [char_begin, char_finish) paired with NFKC folded atom."""

    char_begin: int
    char_finish: int
    original_slice: str
    folded_atom: str
    lexeme_type: str


@dataclass(frozen=True)
class IncidentContextSlot:
    """Tracked incident slot (train run, station, fault code, line) carried across turns."""

    key: str
    val: str
    origin_turn: int
    inherited: bool = False


@dataclass(frozen=True)
class ParsedIncidentTurn:
    """Structured parse output ready for bitmask ACL gating and playbook retrieval."""

    incident_thread: str
    turn_seq: int
    raw_utterance: str
    expanded_query: str
    lexemes: tuple[RawLexemeSpan, ...]
    slots: tuple[IncidentContextSlot, ...]
    search_tokens: tuple[str, ...]
    resolved_markers: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "incident_thread": self.incident_thread,
            "turn_seq": self.turn_seq,
            "raw_utterance": self.raw_utterance,
            "expanded_query": self.expanded_query,
            "lexemes": [
                {
                    "char_begin": lx.char_begin,
                    "char_finish": lx.char_finish,
                    "original_slice": lx.original_slice,
                    "folded_atom": lx.folded_atom,
                    "lexeme_type": lx.lexeme_type,
                }
                for lx in self.lexemes
            ],
            "slots": [
                {
                    "key": sl.key,
                    "val": sl.val,
                    "origin_turn": sl.origin_turn,
                    "inherited": sl.inherited,
                }
                for sl in self.slots
            ],
            "search_tokens": list(self.search_tokens),
            "resolved_markers": list(self.resolved_markers),
        }
