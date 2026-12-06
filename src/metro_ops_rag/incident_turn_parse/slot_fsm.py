"""Finite-state raw span scanner and metro dispatcher multi-turn slot resolver."""

from __future__ import annotations

import re
import unicodedata

from .contracts import IncidentContextSlot, ParsedIncidentTurn, RawLexemeSpan, ThreadUtterance

_TRAIN_RUN_PATTERN = re.compile(r"\b[TGDC]?\d{3,5}\b")
_STATION_PATTERN = re.compile(r"\bSTA-[A-Z0-9-]{2,14}\b", re.IGNORECASE)
_FAULT_PATTERN = re.compile(r"\bFLT-[A-Z0-9-]{2,16}\b", re.IGNORECASE)
_LINE_PATTERN = re.compile(r"(?:10|[1-9])\s*号线")

_METRO_PRONOUNS: tuple[tuple[str, str], ...] = (
    ("该车次", "train_run"),
    ("涉事列车", "train_run"),
    ("该站点", "station_code"),
    ("该区间", "station_code"),
    ("该故障", "fault_code"),
    ("上述故障", "fault_code"),
    ("本线", "line_tag"),
    ("该线路", "line_tag"),
)


def _classify_rune(ch: str) -> str:
    if unicodedata.category(ch).startswith("M"):
        return "MARK"
    norm = unicodedata.normalize("NFKC", ch)
    if norm.isascii() and (norm.isalnum() or norm in {".", "-", "/", "_"}):
        return "ALNUM"
    if "\u4e00" <= ch <= "\u9fff":
        return "HAN"
    return "OTHER"


def fsm_extract_raw_spans(utterance: str) -> list[RawLexemeSpan]:
    """Scan raw utterance via explicit FSM preserving original [char_begin, char_finish) offsets."""
    spans: list[RawLexemeSpan] = []
    state = "IDLE"
    start_idx = 0
    length = len(utterance)

    def _emit(end_idx: int, lex_type: str) -> None:
        raw_part = utterance[start_idx:end_idx]
        folded = unicodedata.normalize("NFKC", raw_part).lower().strip(".")
        if folded:
            spans.append(RawLexemeSpan(start_idx, end_idx, raw_part, folded, lex_type))

    for pos in range(length):
        cls = _classify_rune(utterance[pos])
        if state == "IDLE":
            if cls == "ALNUM":
                state = "IN_ALNUM"
                start_idx = pos
            elif cls == "HAN":
                state = "IN_HAN"
                start_idx = pos
        elif state == "IN_ALNUM":
            if cls in {"ALNUM", "MARK"}:
                continue
            _emit(pos, "ALNUM")
            if cls == "HAN":
                state = "IN_HAN"
                start_idx = pos
            else:
                state = "IDLE"
        elif state == "IN_HAN":
            if cls == "HAN":
                continue
            _emit(pos, "HAN")
            if cls == "ALNUM":
                state = "IN_ALNUM"
                start_idx = pos
            else:
                state = "IDLE"

    if state == "IN_ALNUM":
        _emit(length, "ALNUM")
    elif state == "IN_HAN":
        _emit(length, "HAN")
    return spans


def extract_incident_slots(text: str) -> dict[str, str]:
    """Identify metro train run, station, fault code, and line tags."""
    folded = unicodedata.normalize("NFKC", text)
    found: dict[str, str] = {}
    if m := _LINE_PATTERN.search(folded):
        found["line_tag"] = re.sub(r"\s+", "", m.group(0))
    if m := _STATION_PATTERN.search(folded):
        found["station_code"] = m.group(0).upper()
    if m := _FAULT_PATTERN.search(folded):
        found["fault_code"] = m.group(0).upper()
    if m := _TRAIN_RUN_PATTERN.search(folded):
        candidate = m.group(0).upper()
        if not candidate.isdigit() or len(candidate) >= 3:
            found["train_run"] = candidate
    return found


def build_search_tokens(raw_text: str) -> list[str]:
    """Create search terms from raw FSM spans (alnum splits + Han 2-grams)."""
    lexemes = fsm_extract_raw_spans(raw_text)
    out: list[str] = []
    seen: set[str] = set()
    for lx in lexemes:
        if lx.lexeme_type == "ALNUM":
            for part in re.split(r"[-_/]+", lx.folded_atom):
                if len(part) >= 2 and part not in seen:
                    seen.add(part)
                    out.append(part)
            if lx.folded_atom not in seen:
                seen.add(lx.folded_atom)
                out.append(lx.folded_atom)
        elif lx.lexeme_type == "HAN":
            word = lx.folded_atom
            if len(word) <= 2:
                if word not in seen:
                    seen.add(word)
                    out.append(word)
            else:
                for i in range(len(word) - 1):
                    bg = word[i : i + 2]
                    if bg not in seen:
                        seen.add(bg)
                        out.append(bg)
    return out


def parse_incident_thread_turn(
    incident_thread: str,
    turn_seq: int,
    utterance: str,
    prior_turns: list[ThreadUtterance],
) -> ParsedIncidentTurn:
    """Resolve multi-turn metro incident slots and produce expanded query tokens."""
    if not utterance or not utterance.strip():
        raise ValueError("Incident utterance cannot be blank")

    carry: dict[str, tuple[str, int]] = {}
    for prev in sorted(prior_turns, key=lambda item: item.turn_seq):
        slots = extract_incident_slots(prev.utterance)
        if prev.line_tag and "line_tag" not in slots:
            slots["line_tag"] = prev.line_tag
        for k, v in slots.items():
            carry[k] = (v, prev.turn_seq)

    curr_slots = extract_incident_slots(utterance)
    expanded = unicodedata.normalize("NFKC", utterance).strip()
    markers: list[str] = []
    slot_objs: list[IncidentContextSlot] = []
    seen_keys: set[str] = set()

    for k, v in sorted(curr_slots.items()):
        slot_objs.append(IncidentContextSlot(key=k, val=v, origin_turn=turn_seq, inherited=False))
        seen_keys.add(k)

    for pronoun, target_key in _METRO_PRONOUNS:
        if pronoun in expanded and target_key in carry:
            val, origin = carry[target_key]
            expanded = expanded.replace(pronoun, val)
            markers.append(f"{pronoun}=>{val}")
            if target_key not in seen_keys:
                slot_objs.append(IncidentContextSlot(key=target_key, val=val, origin_turn=origin, inherited=True))
                seen_keys.add(target_key)

    for k, (val, origin) in sorted(carry.items()):
        if k not in seen_keys:
            slot_objs.append(IncidentContextSlot(key=k, val=val, origin_turn=origin, inherited=True))
            expanded = f"{expanded} ({k}={val})"

    lexemes = tuple(fsm_extract_raw_spans(utterance))
    tokens = tuple(build_search_tokens(expanded))
    return ParsedIncidentTurn(
        incident_thread=incident_thread,
        turn_seq=turn_seq,
        raw_utterance=utterance,
        expanded_query=expanded,
        lexemes=lexemes,
        slots=tuple(slot_objs),
        search_tokens=tokens,
        resolved_markers=tuple(markers),
    )
