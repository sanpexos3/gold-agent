"""Test offline dei grafici SVG e della catena di fonti dello storico dell'oro."""
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import charts as ch  # noqa: E402
import fetch_prices as fp  # noqa: E402

DAY = 86400
NOW = int(datetime(2026, 12, 19, 21, 0, tzinfo=timezone.utc).timestamp())
T = lambda d, h=16: int(datetime(2026, 12, d, h, tzinfo=timezone.utc).timestamp())


def prices(n=1830):
    base = (NOW // DAY) * DAY
    return {"series": [{"kind": "lbma", "source": "LBMA", "y10": [[base - (n - 1 - i) * DAY, 3000.0 + i] for i in range(n)]}]}


AGENT = {"bars": [{"dealer": "Orovilla", "grams": 10, "points": [[T(d), 1290.0 + d, 111.0] for d in (17, 18, 19)]},
                  {"dealer": "Orovilla", "grams": 20, "points": [[T(19), 2480.0, 111.0]]},
                  {"dealer": "Italpreziosi", "grams": 10, "points": [[T(1), 1200.0, 110.0]]}],   # fuori dalla settimana
         "history": [{"t": "2026-12-18T09:00:00Z", "spot": 110.0}, {"t": "2026-12-01T09:00:00Z", "spot": 100.0}]}


def parse(svg):
    return ET.fromstring(svg)


def lines(svg):
    return [e for e in parse(svg).iter() if e.tag.endswith("polyline")]


class Ticks(unittest.TestCase):
    def test_nice_ticks_cover_range_with_round_steps(self):
        t = ch.nice_ticks(104.3, 133.7)
        step = t[1] - t[0]
        self.assertLessEqual(t[0], 104.3)
        self.assertGreater(t[-1], 133.7 - step)                      # l'ultima tacca e' a meno di un passo dal massimo
        self.assertLessEqual(len(t), 8)
        self.assertEqual({round(b - a, 6) for a, b in zip(t, t[1:])}, {t[1] - t[0]})
        self.assertEqual(ch.nice_ticks(5, 5)[0] <= 5 <= ch.nice_ticks(5, 5)[-1], True)   # intervallo nullo non esplode


class Svg(unittest.TestCase):
    def test_two_weeks_chart_series_and_window(self):
        svg = ch.two_weeks_chart(prices(), AGENT, NOW)
        parse(svg)                                                   # XML valido
        self.assertIn("Orovilla 10 g", svg)
        self.assertIn("Orovilla 20 g", svg)
        self.assertNotIn("Italpreziosi", svg)                        # il suo unico punto (1 dicembre) e' fuori dalle 2 settimane
        self.assertIn("Ultime 2 settimane", svg)
        self.assertIn("Oro (fixing LBMA) e spot", svg)
        self.assertEqual(len(lines(svg)), 2)                         # oro e Orovilla 10 g (il 20 g ha un solo punto: puntino)
        self.assertIn("<circle", svg)
        self.assertIn('stroke-dasharray="5 3"', svg)                 # il 20 g e' tratteggiato

    def test_five_year_chart_is_dense_gold_plus_dealer_dots(self):
        svg = ch.five_year_chart(prices(), AGENT, NOW)
        parse(svg)
        gold = lines(svg)[0].get("points").split()
        self.assertGreater(len(gold), 1500)                          # ~5 anni di punti giornalieri
        self.assertEqual(svg.count("<circle"), 3 + 1 + 1)            # puntini: Orovilla 10 g (3), Orovilla 20 g (1), Italpreziosi (1)

    def test_empty_states_explain(self):
        svg = ch.five_year_chart(None, {"bars": []}, NOW)
        self.assertIn("Dati non disponibili", svg)
        self.assertIn("Storico dell&apos;oro non disponibile", svg.replace("'", "&apos;"))
        parse(svg)
        parse(ch.two_weeks_chart(None, None, NOW))

    def test_title_is_escaped(self):
        parse(ch.chart_svg("A & B <x>", [], 0, 1, []))


class GoldChain(unittest.TestCase):
    def days(self, n):
        return [(1_700_000_000 + i * DAY, 3000.0 + i) for i in range(n)]

    def test_falls_through_to_next_source_and_reports_notes(self):
        with mock.patch.object(fp, "lbma", side_effect=ConnectionError("403")), \
             mock.patch.object(fp, "yahoo", side_effect=ValueError("429")), \
             mock.patch.object(fp, "_src_stooq", return_value=self.days(400)), \
             mock.patch.object(fp, "SOURCES", (("LBMA", fp._src_lbma), ("Yahoo oro/cambio", fp._src_yahoo_futures),
                                               ("Stooq", fp._src_stooq))):
            pts, src, notes = fp.gold_daily()
        self.assertEqual(src, "Stooq")
        self.assertEqual(len(pts), 400)
        self.assertEqual([n.split(":")[0] for n in notes], ["LBMA", "Yahoo oro/cambio"])
        self.assertIn("ConnectionError", notes[0])

    def test_short_series_is_rejected_and_all_fail_gives_empty(self):
        with mock.patch.object(fp, "SOURCES", (("A", lambda: self.days(10)), ("B", lambda: 1 / 0))):
            pts, src, notes = fp.gold_daily()
        self.assertEqual((pts, src), ([], ""))
        self.assertEqual(notes[0], "A: solo 10 giorni")
        self.assertIn("ZeroDivisionError", notes[1])

    def test_dbnomics_parsing(self):
        payload = {"series": {"docs": [{"period": ["2026-12-17", "2026-12-18", "2026-12-19"], "value": [3400.5, "NA", 3410.0]}]}}
        with mock.patch.object(fp, "get_json", return_value=payload):
            out = fp._src_dbnomics()
        self.assertEqual([v for _, v in out], [3400.5, 3410.0])

    def test_status_file_is_written_even_on_total_failure(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = tmp / "c.toml"
        cfg.write_text("[agent]\n", encoding="utf-8")
        out = tmp / "docs" / "data" / "prices.json"
        with mock.patch.object(fp, "SOURCES", (("A", lambda: 1 / 0),)), mock.patch.object(fp, "lbma_fix_today", return_value={}):
            self.assertEqual(fp.main(["--config", str(cfg), "--out", str(out)]), 1)
        st = json.loads((out.parent / "prices_status.json").read_text(encoding="utf-8"))
        self.assertFalse(st["ok"])
        self.assertIn("nessuna fonte", st["errors"][0])
        self.assertIn("ZeroDivisionError", st["notes"][0])
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
