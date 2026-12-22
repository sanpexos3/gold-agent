"""Test offline della pipeline dati del grafico e della logica JavaScript della pagina."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fetch_prices as fp  # noqa: E402


def ts(y, m, d, h=0, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp())


def yahoo_payload(times, closes, currency="EUR", gmtoffset=3600):
    return {"chart": {"result": [{"meta": {"currency": currency, "gmtoffset": gmtoffset},
                                  "timestamp": times, "indicators": {"quote": [{"close": closes}]}}]}}


LBMA = [{"d": "2026-12-10", "v": [4000, 3000, 3500.5]}, {"d": "2026-12-11", "v": [4010, 3010, None]},
        {"d": "2026-12-12", "v": [4020, 3020, 3510.25]}]


class Parsing(unittest.TestCase):
    def test_lbma_skips_missing_eur_and_sorts(self):
        with mock.patch.object(fp, "get_json", return_value=list(reversed(LBMA))):
            out = fp.lbma("pm")
        self.assertEqual(out, [(ts(2026, 12, 10), 3500.5), (ts(2026, 12, 12), 3510.25)])

    def test_yahoo_skips_none_closes(self):
        payload = yahoo_payload([1, 2, 3], [10.0, None, 12.0])
        with mock.patch.object(fp, "get_json", return_value=payload):
            pts, meta = fp.yahoo("X", "1d", "5m")
        self.assertEqual(pts, [(1, 10.0), (3, 12.0)])
        self.assertEqual(meta["currency"], "EUR")

    def test_yahoo_no_result_raises(self):
        with mock.patch.object(fp, "get_json", return_value={"chart": {"result": None}}):
            with self.assertRaises(ValueError):
                fp.yahoo("X", "1d", "5m")

    def test_to_day_uses_exchange_offset_and_keeps_last_bar(self):
        # 23:30 UTC con offset +1h e' gia' il giorno dopo in borsa
        pts = [(ts(2026, 12, 10, 8), 1.0), (ts(2026, 12, 10, 16), 2.0), (ts(2026, 12, 10, 23, 30), 3.0)]
        out = fp.to_day(pts, {"gmtoffset": 3600})
        self.assertEqual(out, [(ts(2026, 12, 10), 2.0), (ts(2026, 12, 11), 3.0)])

    def test_clean_sorts_dedupes_rounds(self):
        self.assertEqual(fp.clean([(2, 1.234567), (1, 5), (2, 9.87654321)]), [[1, 5.0], [2, 9.8765]])


class Symbols(unittest.TestCase):
    def test_resolve_prefers_eur_listing_on_preferred_exchange(self):
        search = {"quotes": [{"symbol": "IGLN.L"}, {"symbol": "EGLN.DE"}, {"symbol": "SGLN.MI"}]}

        def fake_yahoo(sym, rng, interval):
            return [(1, 1.0), (2, 1.1), (3, 1.2)], {"currency": {"IGLN.L": "USD", "EGLN.DE": "EUR", "SGLN.MI": "EUR"}[sym]}

        with mock.patch.object(fp, "get_json", return_value=search), mock.patch.object(fp, "yahoo", fake_yahoo):
            self.assertEqual(fp.resolve("IE00B4ND3602"), "SGLN.MI")  # .MI viene prima di .DE

    def test_resolve_none_when_no_eur(self):
        with mock.patch.object(fp, "get_json", return_value={"quotes": [{"symbol": "A.L"}]}), \
             mock.patch.object(fp, "yahoo", return_value=([(1, 1.0)], {"currency": "GBP"})):
            self.assertIsNone(fp.resolve("X"))

    def test_spot_fallback_to_futures_over_eurusd(self):
        def fake_yahoo(sym, rng, interval):
            if sym == "XAUEUR=X":
                raise ValueError("no")
            if sym == "GC=F":
                return [(100, 4000.0), (200, 4100.0)], {}
            return [(100, 1.10)], {}  # EURUSD: il secondo punto riusa l'ultimo cambio

        with mock.patch.object(fp, "yahoo", fake_yahoo):
            out = fp.spot_intraday()
        self.assertEqual([t for t, _ in out], [100, 200])
        self.assertAlmostEqual(out[0][1], 4000 / 1.10)
        self.assertAlmostEqual(out[1][1], 4100 / 1.10)


class Build(unittest.TestCase):
    CFG = {"etc": [{"id": "a", "name": "ETC A", "isin": "IE1", "ter": 0.12},
                   {"id": "b", "name": "ETC B", "isin": "IE2"},
                   {"id": "c", "name": "ETC C", "isin": "IE3", "symbol": "C.MI"}]}

    def fake(self, kind="pm"):
        return [(ts(2026, 12, d), 3500.0 + d) for d in (10, 11, 12)]

    def test_build_collects_errors_without_failing(self):
        def fake_resolve(isin, name=""):
            return {"IE1": ["A.MI"], "IE2": []}[isin]

        def fake_yahoo(sym, rng, interval):
            if sym == "C.MI":
                raise ValueError("boom")
            if interval == "5m":
                return [(ts(2026, 12, 12, 9), 10.0), (ts(2026, 12, 12, 9, 5), 10.1)], {"currency": "EUR"}
            return [(ts(2026, 8, 1) + i * 86400 + 8 * 3600, 70.0 + i / 10) for i in range(130)], {"currency": "EUR", "gmtoffset": 3600}

        with mock.patch.object(fp, "MIN_HISTORY", 2), mock.patch.object(fp, "lbma", self.fake), \
             mock.patch.object(fp, "resolve_all", fake_resolve), \
             mock.patch.object(fp, "yahoo", fake_yahoo), mock.patch.object(fp, "spot_intraday",
                                                                         return_value=[(1, 3500.0), (2, 3501.0)]):
            data = fp.build(self.CFG)
        ids = [s["id"] for s in data["series"]]
        self.assertEqual(ids, ["lbma", "a"])
        self.assertEqual(len(data["errors"]), 2)  # ETC B senza simbolo, ETC C in errore
        for s in data["series"]:
            times = [p[0] for p in s["y10"]]
            self.assertEqual(times, sorted(set(times)))
        self.assertEqual(data["series"][0]["d1"], [[1, 3500.0], [2, 3501.0]])

    def test_main_writes_file_and_fails_when_empty(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = tmp / "c.toml"
        cfg.write_text("[agent]\n", encoding="utf-8")
        out = tmp / "docs" / "data" / "prices.json"
        good = {"generated": "x", "fix": {}, "errors": [],
                "series": [{"id": "lbma", "y10": [[1, 1.0], [2, 2.0]], "d1": []}]}
        with mock.patch.object(fp, "build", return_value=good):
            self.assertEqual(fp.main(["--config", str(cfg), "--out", str(out)]), 0)
        self.assertEqual(json.loads(out.read_text())["series"][0]["id"], "lbma")
        out.unlink()
        with mock.patch.object(fp, "build", return_value={**good, "series": []}):
            self.assertEqual(fp.main(["--config", str(cfg), "--out", str(out)]), 1)
        self.assertFalse(out.exists())  # non sovrascrive con dati vuoti


@unittest.skipUnless(shutil.which("node"), "node non disponibile")
class PageCore(unittest.TestCase):
    """Esegue con node il blocco <core> della pagina: finestre comuni e normalizzazione."""

    def run_js(self, body):
        html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        core = re.search(r"// <core>(.*?)// </core>", html, re.S).group(1)
        res = subprocess.run(["node", "-e", core + "\n" + body], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_common_window_and_normalisation(self):
        day = 86400
        body = """
        const A={id:'a',y10:[[0,100],[1*%d,110],[2*%d,121],[3*%d,133.1]]};
        const B={id:'b',y10:[[1*%d,50],[2*%d,55],[3*%d,60]]};        // parte un giorno dopo
        const r=prepare([A,B],'10A');
        console.log(JSON.stringify({start:r.start,end:r.end,chgA:r.items[0].chg,chgB:r.items[1].chg,
          firstA:r.items[0].pct[0],lenA:r.items[0].pct.length}));
        """ % ((day,) * 6)
        out = self.run_js(body)
        self.assertEqual(out["start"], day)               # parte dalla serie piu' giovane
        self.assertEqual(out["end"], 3 * day)
        self.assertAlmostEqual(out["chgA"], (133.1 / 110 - 1) * 100)   # base = valore alla data comune
        self.assertAlmostEqual(out["chgB"], 20.0)
        self.assertEqual(out["firstA"], [day, 0])
        self.assertEqual(out["lenA"], 3)

    def test_range_slice_uses_last_point_as_anchor(self):
        day = 86400
        pts = ",".join(f"[{i * day},{100 + i}]" for i in range(200))
        body = "const S={id:'s',y10:[%s]};console.log(JSON.stringify([sliceSeries(S,'1M').length,sliceSeries(S,'3M').length,sliceSeries(S,'10A').length]))" % pts
        self.assertEqual(self.run_js(body), [32, 93, 200])

    def test_no_overlap_returns_no_items(self):
        body = """
        const A={id:'a',d1:[[0,1],[10,2]]}, B={id:'b',d1:[[100,1],[110,2]]};
        console.log(JSON.stringify(prepare([A,B],'1G').items.length));
        """
        self.assertEqual(self.run_js(body), 0)


if __name__ == "__main__":
    unittest.main()


class RealWorldFixes(unittest.TestCase):
    """Correzioni nate dal log reale di GitHub Actions."""

    def test_resolve_skips_eur_symbols_without_prices_and_tries_the_name(self):
        def fake_get(url, params=None, **kw):
            q = params["q"]
            return {"quotes": [{"symbol": "EMPTY.MI"}]} if q == "IE00X" else {"quotes": [{"symbol": "GOOD.DE"}]}

        def fake_yahoo(sym, rng, interval):
            pts = [] if sym == "EMPTY.MI" else [(1, 1.0), (2, 1.0), (3, 1.0)]
            return pts, {"currency": "EUR"}

        with mock.patch.object(fp, "get_json", side_effect=fake_get), mock.patch.object(fp, "yahoo", fake_yahoo):
            self.assertEqual(fp.resolve("IE00X", "Invesco Physical Gold (IE00X)"), "GOOD.DE")

    def test_etc_with_too_few_days_is_an_error_not_an_empty_series(self):
        cfg = {"etc": [{"id": "a", "name": "A", "isin": "I", "symbol": "A.MI"}]}
        few = [(ts(2026, 12, 10, 8), 70.0), (ts(2026, 12, 11, 8), 71.0)]
        with mock.patch.object(fp, "gold_daily", return_value=([[1, 2.0], [2, 3.0]], "Yahoo oro/cambio", ["LBMA: HTTPError: 403"])), \
             mock.patch.object(fp, "yahoo", return_value=(few, {"currency": "EUR"})), \
             mock.patch.object(fp, "spot_intraday", return_value=[]), mock.patch.object(fp, "lbma_fix_today", return_value={}):
            data = fp.build(cfg)
        self.assertEqual([s["id"] for s in data["series"]], ["lbma"])
        self.assertIn("solo 2 giorni", data["errors"][0])
        self.assertEqual(data["notes"], ["LBMA: HTTPError: 403"])

    def test_gold_series_is_named_after_its_real_source(self):
        for src, name, short in [("LBMA", "Lingotto LBMA (€/oncia)", "LBMA"), ("Yahoo oro/cambio", "Oro, future in euro (€/oncia)", "Oro")]:
            with mock.patch.object(fp, "gold_daily", return_value=([[1, 2.0], [2, 3.0]], src, [])), \
                 mock.patch.object(fp, "spot_intraday", return_value=[]), mock.patch.object(fp, "lbma_fix_today", return_value={}):
                s = fp.build({})["series"][0]
            self.assertEqual((s["name"], s["short"], s["source"]), (name, short, src))


class SymbolCandidates(unittest.TestCase):
    """Dal log del 22/12: iShares passava da 1.383 giorni a 'solo 13 giorni' perche' si fermava al primo simbolo."""
    CFG = {"etc": [{"id": "ish", "name": "iShares Physical Gold (IE00)", "isin": "IE00"}]}

    def run_build(self, history):
        def fake_yahoo(sym, rng, interval):
            if interval == "5m":
                return [], {}
            n = history[sym]
            return [(ts(2026, 1, 1, 8) + i * 86400, 60.0 + i / 50) for i in range(n)], {"currency": "EUR", "gmtoffset": 3600}
        with mock.patch.object(fp, "gold_daily", return_value=([[1, 2.0], [2, 3.0]], "LBMA", [])), \
             mock.patch.object(fp, "resolve_all", return_value=list(history)), mock.patch.object(fp, "yahoo", fake_yahoo), \
             mock.patch.object(fp, "spot_intraday", return_value=[]), mock.patch.object(fp, "lbma_fix_today", return_value={}):
            return fp.build(self.CFG)

    def test_skips_young_listing_and_takes_the_next_symbol(self):
        data = self.run_build({"SGLN.MI": 13, "EGLN.DE": 500})
        etc = [s for s in data["series"] if s["id"] == "ish"][0]
        self.assertEqual((etc["symbol"], len(etc["y10"])), ("EGLN.DE", 500))
        self.assertEqual(data["errors"], [])

    def test_error_lists_every_symbol_tried(self):
        data = self.run_build({"SGLN.MI": 13, "EGLN.DE": 40})
        self.assertEqual([s["id"] for s in data["series"]], ["lbma"])
        self.assertIn("SGLN.MI: solo 13 giorni", data["errors"][0])
        self.assertIn("EGLN.DE: solo 40 giorni", data["errors"][0])
