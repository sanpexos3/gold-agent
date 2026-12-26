"""Test offline della pagina di stato dell'agente (docs/agente.html + data/agent.json)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gold_agent as ga  # noqa: E402

STONEX = ("<div>1191,78 €</div><div>Lordo incl. IVA</div><div>Premio: 30,00 € (2,58%)</div>"
          "<div>Disponibilità: 980</div><div>Riacquisto 1.150,10 €</div>")
SOLD_OUT = STONEX.replace("1191,78", "1169,67").replace("980", "0")
CFG = ('[agent]\ntarget_grams=10\nmin_age_minutes=180\n[signal]\nmax_total_over_spot_pct={"10"=10.0}\n'
       '[[dealers]]\nname="A"\nproduct="in stock"\nurl="http://a"\ngrams=10\nshipping_flat=29.9\n'
       "price_regex='([\\d.]+,\\d{2})\\s*€\\s*Lordo incl\\. IVA'\nin_stock_regex='Disponibilità:\\s*[1-9]'\n"
       '[[dealers]]\nname="B"\nproduct="sold out"\nurl="http://b"\ngrams=10\nshipping_flat=29.9\n'
       "price_regex='([\\d.]+,\\d{2})\\s*€\\s*Lordo incl\\. IVA'\nin_stock_regex='Disponibilità:\\s*[1-9]'\n"
       '[[dealers]]\nname="C"\nproduct="rotto"\nurl="http://c"\ngrams=10\n')


class Resp:
    def __init__(self, text):
        self.text = text


def fake_get(url, timeout=25):
    if url == "http://a":
        return Resp(STONEX)
    if url == "http://b":
        return Resp(SOLD_OUT)
    raise ConnectionError("giu'")


class AgentPage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = self.tmp / "c.toml"
        self.cfg.write_text(CFG, encoding="utf-8")
        self.page = self.tmp / "docs" / "data" / "agent.json"
        self.out = self.tmp / "gh_output"
        series = [(f"d{i}", 115.0) for i in range(300)]
        self.patches = [mock.patch.object(ga, "DATA", self.tmp / "data"),
                        mock.patch.object(ga, "http_get", side_effect=fake_get),
                        mock.patch.object(ga, "ref_spot", return_value=(112.0, "test")),
                        mock.patch.object(ga, "history", return_value=(series, "test")),
                        mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(self.out)})]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def run_main(self, *extra):
        return ga.main(["--config", str(self.cfg), "--pages", "--page-json", str(self.page), *extra])

    def test_report_content(self):
        self.assertEqual(self.run_main(), 0)
        d = json.loads(self.page.read_text(encoding="utf-8"))
        self.assertEqual(d["verdict"], "COMPRA")
        self.assertEqual(d["grams"], 10.0)
        self.assertEqual(d["spot"]["eur_g"], 112.0)
        self.assertEqual([q["dealer"] for q in d["quotes"]], ["A", "B"])  # prima il disponibile, poi l'esaurito
        self.assertTrue(d["quotes"][0]["available"])
        self.assertFalse(d["quotes"][1]["available"])
        self.assertAlmostEqual(d["quotes"][0]["total"], 1221.68)
        self.assertAlmostEqual(d["quotes"][0]["loss_pct"], (1221.68 - 1150.10) / 1221.68 * 100, places=2)
        self.assertEqual([e["dealer"] for e in d["errors"]], ["C"])
        self.assertEqual(d["thresholds"]["max_total_over_spot_pct"], 10.0)
        self.assertEqual(len(d["history"]), 1)
        self.assertEqual(d["history"][0]["verdict"], "COMPRA")
        self.assertIn("ran=true", self.out.read_text())

    def test_fresh_report_skips_dealers_unless_forced(self):
        self.run_main()
        ga.http_get.reset_mock()
        self.assertEqual(self.run_main(), 0)                       # report recente: non rilegge i siti
        ga.http_get.assert_not_called()
        self.assertIn("ran=false", self.out.read_text())
        self.assertEqual(len(json.loads(self.page.read_text())["history"]), 1)
        self.run_main("--force")                                    # forzato: rilegge e allunga lo storico
        self.assertEqual(len(json.loads(self.page.read_text())["history"]), 2)

    def test_stale_report_is_refreshed(self):
        self.run_main()
        d = json.loads(self.page.read_text())
        d["generated"] = "2026-01-01T00:00:00Z"
        self.page.write_text(json.dumps(d), encoding="utf-8")
        self.run_main()
        self.assertEqual(len(json.loads(self.page.read_text())["history"]), 2)

    def test_no_write_leaves_files_alone(self):
        ga.main(["--config", str(self.cfg), "--pages", "--page-json", str(self.page), "--no-write"])
        self.assertFalse(self.page.exists())
        self.assertFalse((self.tmp / "data" / "history.csv").exists())

    def test_telegram_only_no_ntfy(self):
        with mock.patch.dict(os.environ, {"NTFY_TOPIC": "x"}, clear=False), \
             mock.patch.object(ga.requests, "post") as post:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            os.environ.pop("TELEGRAM_CHAT_ID", None)
            self.assertFalse(ga.send("ciao"))
            post.assert_not_called()
            with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}):
                self.assertTrue(ga.send("ciao"))
            self.assertIn("api.telegram.org", post.call_args[0][0])


@unittest.skipUnless(shutil.which("node"), "node non disponibile")
class PageCore(unittest.TestCase):
    def run_js(self, body):
        html = (ROOT / "docs" / "agente.html").read_text(encoding="utf-8")
        core = re.search(r"// <core>(.*?)// </core>", html, re.S).group(1)
        res = subprocess.run(["node", "-e", core + "\n" + body], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_transitions_only_when_verdict_changes(self):
        body = ("const h=['ASPETTA','ASPETTA','COMPRA','COMPRA','ASPETTA'].map((v,i)=>({t:i,verdict:v}));"
                "console.log(JSON.stringify(transitions(h).map(r=>r.t)))")
        self.assertEqual(self.run_js(body), [0, 2, 4])

    def test_spark_scales_and_skips_gaps(self):
        out = self.run_js("const s=spark([1,null,3],300,80);console.log(JSON.stringify({d:s.d,lo:s.lo,hi:s.hi}))")
        self.assertEqual((out["lo"], out["hi"]), (1, 3))
        self.assertTrue(out["d"].startswith("M0.0 76.0 L300.0 4.0"))   # minimo in basso, massimo in alto

    def test_spark_threshold_extends_scale_and_few_points_is_empty(self):
        out = self.run_js("const s=spark([4,5],300,80,2,8);console.log(JSON.stringify([s.y(2),s.y(8),spark([1],300,80).d]))")
        self.assertEqual(out, [76.0, 4.0, ""])


if __name__ == "__main__":
    unittest.main()


class BarsRecording(unittest.TestCase):
    """Orovilla/Italpreziosi 10 g e 20 g: l'agente registra tutti i tagli e li espone alla pagina Lingotti."""

    def test_all_sizes_recorded_ranking_only_target_and_bars_grow(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = tmp / "c.toml"
        cfg.write_text(CFG + '[[dealers]]\nname="D"\nproduct="20 g"\nurl="http://a"\ngrams=20\nshipping_flat=0\n'
                       "price_regex='([\\d.]+,\\d{2})\\s*€\\s*Lordo incl\\. IVA'\n", encoding="utf-8")
        page, series = tmp / "agent.json", [(f"d{i}", 115.0) for i in range(300)]
        with mock.patch.object(ga, "DATA", tmp / "data"), mock.patch.object(ga, "http_get", side_effect=fake_get), \
             mock.patch.object(ga, "ref_spot", return_value=(112.0, "test")), \
             mock.patch.object(ga, "history", return_value=(series, "test")):
            for i in range(2):
                if i:
                    time.sleep(1.1)   # i giri reali distano minuti: qui basta cambiare il secondo del timestamp
                ga.main(["--config", str(cfg), "--pages", "--page-json", str(page), "--force"])
        d = json.loads(page.read_text(encoding="utf-8"))
        self.assertEqual([q["dealer"] for q in d["quotes"]], ["A", "B"])      # classifica: solo il taglio da 10 g
        by = {b["id"]: b for b in d["bars"]}
        self.assertEqual(sorted(by), ["a-10", "d-20"])                         # B e' esaurito: nessuna linea
        self.assertEqual(len(by["a-10"]["points"]), 2)
        self.assertEqual(by["d-20"]["grams"], 20)
        # [ts, prezzo, oro spot, spedizione, riacquisto, costo di rivendita, fonte del riacquisto, spedizione nota]
        self.assertEqual(by["a-10"]["points"][0][1:], [1191.78, 112.0, 29.9, 1150.1, 0.0, "sito", 1])
        rows = (tmp / "data" / "quotes.csv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0], ",".join(ga.QUOTE_FIELDS))
        self.assertEqual(len(rows), 1 + 2 * 3)                                 # 3 prezzi letti per giro (A, B, D)

    def test_bars_from_rows_picks_cheapest_available_per_run(self):
        mk = lambda ts, prod, price, av="1": {"ts_utc": ts, "dealer": "StoneX", "product": prod, "grams": "10",
                                              "price": price, "shipping": "0", "spot_eur_g": "112", "available": av}
        rows = [mk("2026-12-01T10:00:00Z", "X", "1200.00"), mk("2026-12-01T10:00:00Z", "Y", "1190.00"),
                mk("2026-12-01T10:00:00Z", "Z", "1100.00", "0"), mk("2026-12-02T10:00:00Z", "X", "1210.00")]
        (s,) = ga.bars_from_rows(rows)
        self.assertEqual([p[1] for p in s["points"]], [1190.0, 1210.0])
        self.assertEqual((s["dealer"], s["grams"], s["product"]), ("StoneX", 10.0, "X"))


@unittest.skipUnless(shutil.which("node"), "node non disponibile")
class LingottiCore(unittest.TestCase):
    def run_js(self, body):
        html = (ROOT / "docs" / "lingotti.html").read_text(encoding="utf-8")
        core = re.search(r"// <core>(.*?)// </core>", html, re.S).group(1)
        res = subprocess.run(["node", "-e", core + "\n" + body], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    DATA = """
    const D=86400,T=1800000000;
    const lb=[];for(let i=0;i<2000;i++)lb.push([T-(1999-i)*D,3000+i]);           // EUR/oncia
    const prices={series:[{kind:'lbma',y10:lb}]};
    const agent={bars:[{id:'orovilla-10',dealer:'Orovilla',grams:10,product:'p',points:[[T-D,1290,110],[T,1289,111]]},
                       {id:'orovilla-20',dealer:'Orovilla',grams:20,product:'q',points:[[T,2480,111]]}],
                 history:[{t:new Date((T-D)*1000).toISOString(),spot:110},{t:new Date(T*1000).toISOString(),spot:111}]};
    """

    def test_two_week_lines_and_scaling(self):
        out = self.run_js(self.DATA + "const L=buildLines(agent,prices,10,'2S');"
                          "console.log(JSON.stringify(L.map(l=>[l.id,l.pts.length,l.pts[l.pts.length-1][1]])))")
        by = {i: (n, v) for i, n, v in out}
        self.assertEqual(sorted(by), ["lbma", "orovilla-10", "spot"])           # niente linea per il 20 g
        self.assertAlmostEqual(by["lbma"][1], (3000 + 1999) / 31.1034768 * 10)  # valore dell'oro nel lingotto
        self.assertEqual(by["lbma"][0], 15)                                      # 14 giorni = 15 punti giornalieri
        self.assertEqual(by["spot"][1], 1110)                                    # spot 111 EUR/g x 10 g
        self.assertEqual(by["orovilla-10"], (2, 1289))

    def test_five_years_has_no_spot_and_cuts_history(self):
        out = self.run_js(self.DATA + "const L=buildLines(agent,prices,20,'5A');"
                          "console.log(JSON.stringify(L.map(l=>[l.id,l.pts.length])))")
        self.assertEqual(dict(map(tuple, out)), {"lbma": 1827, "orovilla-20": 1})  # 5 anni = 1826 giorni + 1

    def test_missing_prices_still_returns_dealers(self):
        out = self.run_js(self.DATA + "console.log(JSON.stringify(buildLines(agent,null,10,'2S').map(l=>l.id)))")
        self.assertEqual(out, ["spot", "orovilla-10"])


class StoneXParsing(unittest.TestCase):
    """Dal log reale: la regex del prezzo non trovava nulla. Ora si ripiega su JSON-LD/meta e si legge 'esaurito'."""
    PAGE = ('<html><head><meta property="product:price:amount" content="1169.67"></head><body>'
            "<h1>10 gr Lingotto</h1><div>1.169,67 €</div>{sold}<h2>Clienti hanno acquistato anche</h2>"
            "<div>10 gr Altro ESAURITO</div></body></html>")
    D = {"name": "StoneX", "product": "10 g", "grams": 10, "url": "http://x", "shipping_flat": 29.9,
         "price_regex": r"([\d.]+,\d{2})\s*€\s*Lordo incl\. IVA", "sold_out_regex": "ESAURITO",
         "text_until": "Clienti hanno acquistato anche"}

    def quote(self, sold):
        with mock.patch.object(ga, "http_get", return_value=Resp(self.PAGE.format(sold="<b>ESAURITO</b>" if sold else ""))):
            return ga.fetch_quote(self.D)

    def test_price_falls_back_to_meta_when_regex_misses(self):
        q = self.quote(False)
        self.assertEqual((q.error, q.price), ("", 1169.67))

    def test_sold_out_only_counts_in_the_product_block(self):
        # "ESAURITO" nei prodotti correlati (dopo il blocco del prodotto) non deve escludere il lingotto
        self.assertTrue(self.quote(False).available)
        self.assertFalse(self.quote(True).available)


class BuybackRecording(unittest.TestCase):
    def test_old_quotes_csv_is_migrated_and_buyback_kept(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "data").mkdir()
        old = "ts_utc,dealer,product,grams,price,shipping,spot_eur_g,available\n2026-12-19T10:00:00Z,Orovilla,10 g,10,1289.96,0.00,109.9,1\n"
        (tmp / "data" / "quotes.csv").write_text(old, encoding="utf-8")
        with mock.patch.object(ga, "DATA", tmp / "data"):
            ga.append_quotes([{"ts_utc": "2026-12-22T10:00:00Z", "dealer": "StoneX", "product": "20 g", "grams": "20", "price": "2223.22",
                               "shipping": "29.90", "spot_eur_g": "107.8", "available": "1", "buyback": "2080.00"}])
            rows = ga.read_quotes()
        self.assertEqual(open(tmp / "data" / "quotes.csv", encoding="utf-8").readline().strip(), ",".join(ga.QUOTE_FIELDS))
        self.assertEqual([(r["dealer"], r["buyback"]) for r in rows], [("Orovilla", ""), ("StoneX", "2080.00")])
        (a, b) = ga.bars_from_rows(rows)
        self.assertEqual(a["points"][0][3:], [0.0, None, 0.0, "", 1])           # vecchia riga: nessun riacquisto
        self.assertEqual(b["points"][0][1:], [2223.22, 107.8, 29.9, 2080.0, 0.0, "sito", 1])

    def test_charts_and_report_accept_old_and_new_point_shapes(self):
        import charts as ch
        import report_md as rm
        t = int(datetime(2026, 12, 21, 12, tzinfo=timezone.utc).timestamp())
        bars = [{"dealer": "StoneX", "grams": 20, "product": "Argor", "points": [[t, 2223.22, 107.8, 29.9, 2080.0]]},
                {"dealer": "Orovilla", "grams": 20, "product": "LBMA", "points": [[t, 2429.37, 107.8]]}]
        agent = {"bars": bars, "spot": {"eur_g": 107.8}}
        self.assertEqual(len(ch.dealer_series(agent, t - 100, t + 100)), 2)
        md = "\n".join(rm.bars_section(agent))
        self.assertIn("| Rivenditore | Prezzo | Sped. | Riacq. netto | Perdita | Sull'oro | Letto il |", md)
        self.assertIn("| StoneX · Argor | 2.223,22 € | 29,90 € | 2.080,00 € | 7,7% | +3,1% | 21/12 |", md)   # (2253,12 - 2080) / 2253,12
        self.assertIn("| Orovilla · LBMA | 2.429,37 € | ? | – | – | +12,7% | 21/12 |", md)               # punto vecchio: nulla di noto


class ShippingAndBuybackCosts(unittest.TestCase):
    """Costo di spedizione all'acquisto e costo di rivendita: dai siti dei rivenditori o stimati."""
    SELL_PAGE = ("<h2>10g Gold Bars</h2><p>Selling price 1.052,02 €</p><h2>20g Gold Bars</h2><p>Selling price 2.104,04 €</p>")
    BUY_PAGE = '<meta property="product:price:amount" content="1226.03"><h1>Lingotto</h1>'
    OROV_BUY = "<h1>Vendi</h1><p>Oro Puro 999,9 gr</p><p>107,41 €/gr</p>"
    D = {"name": "Italpreziosi", "product": "10 g", "grams": 10, "url": "http://shop", "shipping_flat": 18.0,
         "shipping_tiers": [[3000, 60.0]], "sell_cost": 60.0, "buyback_url": "http://sell",
         "buyback_regex": r"\b10g Gold Bars\b\D{0,40}?([\d.]+,\d{2})\s*€", "buyback_discount_pct": 3.2}

    def pages(self, url, timeout=25):
        return Resp({"http://shop": self.BUY_PAGE, "http://sell": self.SELL_PAGE, "http://orov": self.OROV_BUY}[url])

    def test_buyback_read_from_a_separate_page_and_resale_cost_added(self):
        with mock.patch.object(ga, "http_get", side_effect=self.pages):
            q = ga.fetch_quote(self.D, spot=108.68)
        self.assertEqual((q.price, q.shipping, q.buyback, q.buyback_src), (1226.03, 18.0, 1052.02, "sito"))
        self.assertEqual(q.net_buyback, 992.02)                                  # 1.052,02 - 60 di corriere di ritiro
        self.assertAlmostEqual(q.loss_pct, (1244.03 - 992.02) / 1244.03 * 100)    # totale pagato = prezzo + spedizione

    def test_per_gram_buyback(self):
        d = {"name": "Orovilla", "product": "20 g", "grams": 20, "url": "http://shop", "buyback_url": "http://orov",
             "buyback_per_gram_regex": r"Oro Puro 999,9 gr\s*([\d.]+,\d{2})\s*€\s*/\s*gr"}
        with mock.patch.object(ga, "http_get", side_effect=self.pages):
            q = ga.fetch_quote(d)
        self.assertAlmostEqual(q.buyback, 107.41 * 20)
        self.assertEqual(q.buyback_src, "sito")

    def test_falls_back_to_estimate_when_the_buyback_page_breaks(self):
        broken = lambda url, timeout=25: Resp(self.BUY_PAGE if url == "http://shop" else "<html>cambiata</html>")
        with mock.patch.object(ga, "http_get", side_effect=broken):
            q = ga.fetch_quote(self.D, spot=108.68)
        self.assertEqual(q.error, "")                                            # il prezzo resta valido
        self.assertEqual(q.buyback_src, "stima")
        self.assertAlmostEqual(q.buyback, 108.68 * 10 * (1 - 0.032), places=2)

    def test_no_estimate_without_spot_or_discount(self):
        d = {k: v for k, v in self.D.items() if k not in ("buyback_regex", "buyback_url", "buyback_discount_pct")}
        with mock.patch.object(ga, "http_get", side_effect=self.pages):
            q = ga.fetch_quote(d, spot=None)
        self.assertEqual((q.buyback, q.loss_pct, q.buyback_src), (None, None, ""))

    def test_shipping_tiers(self):
        d = {"shipping_flat": 18.0, "shipping_tiers": [[3000, 60.0]]}
        self.assertEqual([ga.shipping_cost(d, p) for p in (1200, 2999.99, 3000, 5000)], [18.0, 18.0, 60.0, 60.0])
        self.assertEqual(ga.shipping_cost({"shipping_flat": 29.9, "shipping_free_above": 5000}, 5000), 0.0)
        self.assertEqual(ga.shipping_cost({"shipping_flat": 29.9, "shipping_free_above": 5000}, 4999), 29.9)

    def test_one_request_per_page_within_a_run(self):
        calls = []

        def counting(url, timeout=25):
            calls.append(url)
            return self.pages(url)
        cache = {}
        with mock.patch.object(ga, "http_get", side_effect=counting):
            ga.fetch_quote(self.D, 108.68, cache)
            ga.fetch_quote({**self.D, "grams": 20, "buyback_regex": r"\b20g Gold Bars\b\D{0,40}?([\d.]+,\d{2})\s*€"}, 108.68, cache)
        self.assertEqual(sorted(calls), ["http://sell", "http://shop"])          # la pagina di riacquisto letta una volta sola

    def test_sell_cost_estimate_flag_is_carried_to_the_report_json(self):
        q = ga.Quote("StoneX", "10 g", 10, price=1116.13, shipping=29.9, buyback=1057.19, buyback_src="sito",
                     sell_cost=29.9, sell_cost_estimated=True)
        rep = ga.page_report(datetime(2026, 12, 23, tzinfo=timezone.utc), 10.0, 108.0, "t", None, "t", "ASPETTA", [],
                             [(q, 6.2)], [], [], {"signal": {"max_total_over_spot_pct": {"10": 5.5}}}, [],
                             notes={"StoneX": "nota"})
        j = rep["quotes"][0]
        self.assertEqual((j["sell_cost"], j["sell_cost_estimated"], j["net_buyback"], j["buyback_src"]), (29.9, True, 1027.29, "sito"))
        self.assertAlmostEqual(j["loss_pct"], (1146.03 - 1027.29) / 1146.03 * 100, places=2)
        self.assertEqual(rep["dealer_notes"], {"StoneX": "nota"})


class RealConfigAgainstRepresentativePages(unittest.TestCase):
    """Guardia sulle espressioni di lettura scritte in config.toml (basta un errore di escape in TOML per romperle)."""
    OROV_LIST = ("<h2>Lingotto in Oro puro LBMA da 10g</h2><p>Oro Puro 10 gr - Scopri il lingotto in oro puro LBMA da 10 g, "
                 "realizzato secondo gli standard internazionali.</p><p>1.285,89€</p>"
                 "<h2>Lingotto in Oro puro LBMA da 20g</h2><p>Oro Puro 20 gr - Scopri il lingotto da 20 grammi.</p><p>2.472,10€</p>")
    OROV_SELL = "<h1>Vuoi vendere i tuoi lingotti oro?</h1><div>Lingotto in oro puro 24 carati</div><p>Oro Puro 999,9 gr</p><p>107,41 €/gr</p>"
    ITAL_SELL = ("<nav>10g Gold Bars 20g Gold Bars 50g Gold Bars</nav><h2>10g Gold Bars</h2><p>Selling price 1.052,02 €</p>"
                 "<h2>20g Gold Bars</h2><p>Selling price 2.104,04 €</p>")
    STONEX = '<meta property="product:price:amount" content="1116.13"><h1>10 gr Lingotto</h1><div>Riacquisto 1.057,19 €</div>'

    def read_all(self):
        import tomllib
        cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        calls = []

        def pages(url, timeout=25):
            calls.append(url)
            if url == "https://www.orovilla.com/lingotti-oro-lbma.htm":
                return Resp(self.OROV_LIST)
            if url == "https://www.orovilla.com/compra/lingotti-oro.htm":
                return Resp(self.OROV_SELL)
            if url == "https://shop.italpreziosi.it/en/sell/sell-bars/sell-gold-bars/":
                return Resp(self.ITAL_SELL)
            if "italpreziosi" in url:
                price = "2365.68" if "20g" in url else "1198.33"
                return Resp(f'<meta property="product:price:amount" content="{price}">')
            return Resp(self.STONEX)

        cache = {}
        with mock.patch.object(ga, "http_get", side_effect=pages):
            quotes = [ga.fetch_quote(d, 108.0, cache) for d in cfg["dealers"] if d.get("enabled", True)]
        return quotes, calls

    def by(self, quotes, dealer, grams):
        return next(q for q in quotes if q.dealer == dealer and q.grams == grams)

    def test_italpreziosi(self):
        quotes, _ = self.read_all()
        q10, q20 = self.by(quotes, "Italpreziosi", 10), self.by(quotes, "Italpreziosi", 20)
        self.assertEqual((q10.error, q10.price, q10.shipping, q10.buyback, q10.buyback_src, q10.sell_cost),
                         ("", 1198.33, 18.0, 1052.02, "sito", 60.0))
        self.assertEqual((q20.price, q20.buyback, q20.shipping), (2365.68, 2104.04, 18.0))
        self.assertTrue(q10.shipping_known)

    def test_orovilla(self):
        quotes, _ = self.read_all()
        q10, q20 = self.by(quotes, "Orovilla", 10), self.by(quotes, "Orovilla", 20)
        self.assertEqual((q10.error, q10.price, q20.price), ("", 1285.89, 2472.10))
        self.assertAlmostEqual(q10.buyback, 1074.10)
        self.assertAlmostEqual(q20.buyback, 2148.20)
        self.assertEqual((q10.buyback_src, q10.shipping_known, q10.sell_cost), ("sito", False, 0.0))

    def test_stonex_return_shipping_is_flagged_as_an_estimate(self):
        quotes, _ = self.read_all()
        q = next(q for q in quotes if q.dealer == "StoneX" and q.grams == 10)
        self.assertEqual((q.price, q.shipping, q.buyback, q.sell_cost, q.sell_cost_estimated),
                         (1116.13, 29.9, 1057.19, 29.9, True))
        self.assertAlmostEqual(q.loss_pct, (1146.03 - (1057.19 - 29.9)) / 1146.03 * 100)

    def test_each_shared_page_is_requested_once(self):
        _, calls = self.read_all()
        for url in ("https://www.orovilla.com/lingotti-oro-lbma.htm", "https://www.orovilla.com/compra/lingotti-oro.htm",
                    "https://shop.italpreziosi.it/en/sell/sell-bars/sell-gold-bars/"):
            self.assertEqual(calls.count(url), 1, url)
