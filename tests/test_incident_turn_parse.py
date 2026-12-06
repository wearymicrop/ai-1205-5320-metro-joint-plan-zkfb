"""Unit tests for incident_turn_parse subpackage (including  FSM span alignment)."""

from __future__ import annotations

import unicodedata
import unittest

from metro_ops_rag.incident_turn_parse import IncidentTurnParseService, ThreadUtterance


class TestIncidentTurnParse(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = IncidentTurnParseService()

    def test_extracts_train_station_fault_and_line_slots(self) -> None:
        parsed = self.svc.parse_turn(
            incident_thread="INC-1",
            turn_seq=1,
            utterance="2号线车次 T2018 在 STA-PD-09 发生 FLT-DOOR-04 故障，请核查排烟规程。",
        )
        slots = {s.key: s.val for s in parsed.slots}
        self.assertEqual(slots["line_tag"], "2号线")
        self.assertEqual(slots["train_run"], "T2018")
        self.assertEqual(slots["station_code"], "STA-PD-09")
        self.assertEqual(slots["fault_code"], "FLT-DOOR-04")

    def test_multiturn_pronoun_carryover(self) -> None:
        t1 = ThreadUtterance(turn_seq=1, utterance="1号线车次 T1042 在 STA-XJ-03 发生 FLT-CBTC-11 失联。")
        t2 = self.svc.parse_turn(
            incident_thread="INC-1",
            turn_seq=2,
            utterance="该车次在涉事站点处置上述故障时本线后续列车如何扣停？",
            prior_turns=[t1],
        )
        self.assertIn("T1042", t2.expanded_query)
        self.assertIn("FLT-CBTC-11", t2.expanded_query)
        self.assertIn("1号线", t2.expanded_query)
        self.assertGreaterEqual(len(t2.resolved_markers), 2)

    def test_fsm_raw_span_alignment_under_fullwidth_and_combining_marks(self) -> None:
        # Fullwidth digits, emoji, and combining acute accent must align on raw string.
        raw = "🚇１号线限速２５ｋｍ／ｈ与re\u0301seau信号校验"
        spans = self.svc.verify_raw_spans(raw)
        self.assertTrue(spans)
        for sp in spans:
            self.assertTrue(sp["exact_slice_ok"])
            self.assertEqual(raw[sp["char_begin"] : sp["char_finish"]], sp["original_slice"])
        atoms = [sp["folded_atom"] for sp in spans]
        self.assertTrue(any("25" in a for a in atoms))
        self.assertTrue(any("réseau" in unicodedata.normalize("NFC", a) for a in atoms))

    def test_tokenize_query_produces_alnum_and_han_bigrams(self) -> None:
        toks = self.svc.tokenize_query("限速25km/h以RM模式运行清客")
        self.assertIn("25km", toks)
        self.assertIn("rm", toks)
        self.assertIn("清客", toks)

    def test_blank_utterance_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.parse_turn("INC-X", 1, "  \n ")

    def test_as_dict_roundtrip_fields(self) -> None:
        parsed = self.svc.parse_turn("INC-9", 1, "4号线 STA-HQ-01 站外积水10cm")
        d = parsed.as_dict()
        self.assertEqual(d["incident_thread"], "INC-9")
        self.assertIsInstance(d["lexemes"], list)
        self.assertIsInstance(d["search_tokens"], list)


if __name__ == "__main__":
    unittest.main()
