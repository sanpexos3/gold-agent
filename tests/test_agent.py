"""Test offline: nessuna chiamata di rete. Esegui con:  python -m unittest discover -s tests -v"""
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gold_agent as ga  # noqa: E402

STONEX_HTML = """<html><body><h1>10 gr Lingotto d'Oro | Argor-Heraeus</h1>
<div>1191,78 €</div><div>Lordo incl. IVA</div><div>Premio: 30,00 € (2,58%)</div>
<div>Disponibilità: 980</div><div>Riacquisto 1.150,10 €</div>
<div>ESAURITO</div></body></html>"""

LD_HTML = """<html><head><script type="application/ld+json">
{"@type":"Product","name":"Lingotto 10 g","offers":{"@type":"Offer","price":"1244.45",
"priceCurrency":"EUR","availability":"https://schema.org/InStock"}}</script></head></html>"""

META_HTML = '<html><head><meta property="product:price:amount" content="1.244,45"/></head></html>'
OOS_HTML = ('<script type="application/ld+json">{"offers":[{"price":"500","availability":'
            '"https://schema.org/OutOfStock"}]}</script>')

CFG = {
    "agent": {"target_grams": 10, "buy_by": "", "weekly_digest": True},
    "signal": {"max_total_over_spot_pct": {"5": 12.0, "10": 5.5},
               "hard_max_over_spot_pct": {"5": 16.0, "10": 8.0},
               "max_above_ma20_pct": 1.0, "min_discount_from_high_pct": 0.0},
}


class FakeResp:
    def __init__(self, text):
        self.text = text


class Parsing(unittest.TestCase):
    def test_parse_eur(self):
        self.assertEqual(ga.parse_eur("1.244,45"), 1244.45)
        self.assertEqual(ga.parse_eur("1191,78"), 1191.78)
        self.assertEqual(ga.parse_eur("1244.45"), 1244.45)
        self.assertEqual(ga.parse_eur("11.653,60"), 11653.60)

    def test_eur_format(self):
        self.assertEqual(ga.eur(1244.4), "1.244,40 €")

    def test_generic_price_variants(self):
        self.assertEqual(ga.generic_price(LD_HTML), (1244.45, True))
        self.assertEqual(ga.generic_price(META_HTML), (1244.45, True))
        self.assertEqual(ga.generic_price(OOS_HTML), (500.0, False))
        self.assertEqual(ga.generic_price("<html></html>"), (None, True))

    def test_html_text_strips_tags_and_scripts(self):
        t = ga.html_text("<div>a<script>x=1</script> <b>b</b>&nbsp;c</div>")
        self.assertEqual(t.split(), ["a", "b", "c"])


class Quotes(unittest.TestCase):
    D = {"name": "StoneX", "product": "10 g", "grams": 10, "shipping_flat": 29.9,
         "shipping_free_above": 5000, "url": "http://x",
         "price_regex": r"([\d.]+,\d{2})\s*€\s*Lordo incl\. IVA",
         "premium_regex": r"Premio:\s*([\d.]+,\d{2})\s*€",
         "in_stock_regex": r"Disponibilità:\s*[1-9]"}

    def test_stonex_like_page(self):
        with mock.patch.object(ga, "http_get", return_value=FakeResp(STONEX_HTML)):
            q = ga.fetch_quote(self.D)
        self.assertEqual(q.error, "")
        self.assertEqual(q.price, 1191.78)
        self.assertEqual(q.premium_eur, 30.0)
        self.assertEqual(q.buyback, 1150.10)
        self.assertTrue(q.available)
        self.assertAlmostEqual(q.total, 1221.68)

    def test_free_shipping_threshold(self):
        d = dict(self.D, shipping_free_above=1000)
        with mock.patch.object(ga, "http_get", return_value=FakeResp(STONEX_HTML)):
            q = ga.fetch_quote(d)
        self.assertEqual(q.shipping, 0.0)

    def test_out_of_stock_when_regex_does_not_match(self):
        with mock.patch.object(ga, "http_get", return_value=FakeResp(STONEX_HTML.replace("980", "0"))):
            self.assertFalse(ga.fetch_quote(self.D).available)

    def test_price_not_found_is_reported_not_raised(self):
        with mock.patch.object(ga, "http_get", return_value=FakeResp("<html>niente</html>")):
            q = ga.fetch_quote(self.D)
        self.assertIn("prezzo non trovato", q.error)
        self.assertIsNone(q.price)

    def test_network_error_is_reported_not_raised(self):
        with mock.patch.object(ga, "http_get", side_effect=ConnectionError("giu'")):
            self.assertIn("ConnectionError", ga.fetch_quote(self.D).error)

    def test_manual_quote(self):
        q = ga.fetch_quote({"name": "Banco", "grams": 10, "price": 1180, "buyback": 1100, "shipping_flat": 0})
        self.assertEqual((q.price, q.buyback, q.total), (1180.0, 1100.0, 1180.0))

    def test_over_spot(self):
        # 10 g a 112 EUR/g = 1.120 EUR di metallo; pago 1.178,90 -> +5,26%
        self.assertAlmostEqual(ga.over_spot_pct(1178.9, 10, 112.0), 5.2589, places=3)


class Market(unittest.TestCase):
    def test_indicators_need_history(self):
        self.assertIsNone(ga.indicators([("d", 100.0)] * 10, 100.0))

    def test_indicators_downtrend(self):
        series = [(f"d{i}", 150.0 - i * 0.2) for i in range(300)]  # 150 -> 90.2 in discesa
        mk = ga.indicators(series, None)
        self.assertGreater(mk["drawdown"], 30)
        self.assertLess(mk["vs_ma20"], 0)
        self.assertEqual(round(mk["percentile"]), round(100 / 252))  # e' il minimo della finestra

    def test_indicators_spike(self):
        series = [(f"d{i}", 100.0) for i in range(300)]
        mk = ga.indicators(series, 110.0)
        self.assertGreater(mk["vs_ma20"], 4)
        self.assertEqual(mk["drawdown"], 0.0)


class Decision(unittest.TestCase):
    MK_LOW = {"vs_ma20": -2.0, "drawdown": 25.0}
    MK_HIGH = {"vs_ma20": 3.0, "drawdown": 2.0}

    def test_buy(self):
        v, why = ga.decide(5.0, 10, self.MK_LOW, CFG, date(2026, 12, 13))
        self.assertEqual(v, "COMPRA")

    def test_wait_if_dealer_too_expensive(self):
        v, why = ga.decide(7.0, 10, self.MK_LOW, CFG, date(2026, 12, 13))
        self.assertEqual(v, "ASPETTA")
        self.assertTrue(any("soglia" in w for w in why))

    def test_wait_if_price_spiking(self):
        v, _ = ga.decide(5.0, 10, self.MK_HIGH, CFG, date(2026, 12, 13))
        self.assertEqual(v, "ASPETTA")

    def test_deadline_accepts_worse_price_below_hard_max(self):
        cfg = {**CFG, "agent": {**CFG["agent"], "buy_by": "2026-12-01"}}
        v, _ = ga.decide(7.0, 10, self.MK_LOW, cfg, date(2026, 12, 13))
        self.assertEqual(v, "COMPRA (scadenza)")
        v, _ = ga.decide(9.0, 10, self.MK_LOW, cfg, date(2026, 12, 13))
        self.assertEqual(v, "ASPETTA")

    def test_no_data(self):
        self.assertEqual(ga.decide(None, 10, None, CFG, date.today())[0], "DATI INSUFFICIENTI")

    def test_discount_rule_optional(self):
        cfg = {**CFG, "signal": {**CFG["signal"], "min_discount_from_high_pct": 30.0}}
        self.assertEqual(ga.decide(5.0, 10, self.MK_LOW, cfg, date.today())[0], "ASPETTA")

    def test_missing_history_decides_on_costs_only(self):
        self.assertEqual(ga.decide(5.0, 10, None, CFG, date.today())[0], "COMPRA")


class Notify(unittest.TestCase):
    NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)  # lunedi'

    def test_new_signal_and_weekly_digest(self):
        st = {"last_verdict": "ASPETTA"}
        why = ga.notify_reasons("COMPRA", 5.0, st, [], CFG, self.NOW)
        self.assertIn("nuovo segnale di acquisto", why)
        self.assertIn("riepilogo settimanale", why)
        self.assertEqual(st["last_digest"], "2026-W51")  # il riepilogo non si ripete nella stessa settimana

    def test_no_repeat_signal(self):
        st = {"last_verdict": "COMPRA", "last_digest": "2026-W51"}
        self.assertEqual(ga.notify_reasons("COMPRA", 5.0, st, [], CFG, self.NOW), [])

    def test_new_cost_low(self):
        hist = [{"best_over_pct": "6.0"}] * 20
        st = {"last_verdict": "ASPETTA", "last_digest": "2026-W51"}
        self.assertEqual(ga.notify_reasons("ASPETTA", 5.0, st, hist, CFG, self.NOW), ["nuovo minimo del costo totale"])


class EndToEnd(unittest.TestCase):
    def test_full_run_writes_history_and_prints_report(self):
        series = [(f"d{i}", 115.0) for i in range(300)]  # oro piatto a 115: lo spot di 112 e' sotto la media
        cfg = Path(tempfile.mkdtemp()) / "c.toml"
        cfg.write_text(
            '[agent]\ntarget_grams=10\n[signal]\nmax_total_over_spot_pct={"10"=10.0}\n'
            '[[dealers]]\nname="StoneX"\nproduct="10 g"\nurl="http://x"\ngrams=10\nshipping_flat=29.9\n'
            "price_regex='([\\d.]+,\\d{2})\\s*€\\s*Lordo incl\\. IVA'\n"
            "premium_regex='Premio:\\s*([\\d.]+,\\d{2})\\s*€'\n", encoding="utf-8")
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(ga, "DATA", tmp), \
             mock.patch.object(ga, "http_get", return_value=FakeResp(STONEX_HTML)), \
             mock.patch.object(ga, "ref_spot", return_value=(112.0, "test")), \
             mock.patch.object(ga, "history", return_value=(series, "test")), \
             mock.patch.object(ga, "send") as send:
            rc = ga.main(["--config", str(cfg), "--notify"])
        self.assertEqual(rc, 0)
        self.assertTrue((tmp / "history.csv").exists())
        self.assertIn("COMPRA", (tmp / "state.json").read_text())
        send.assert_called()  # primo run: nuovo segnale


if __name__ == "__main__":
    unittest.main()
