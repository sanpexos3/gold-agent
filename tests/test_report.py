"""Test offline del report Markdown (ORO.md e storico mensile)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import report_md as rm  # noqa: E402

DAY = 86400
T0 = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)


def series(base, n=20, start=0, step=1.0, **kw):
    return {"y10": [[T0 + (start + i) * DAY, base + i * step] for i in range(n)], "d1": [], **kw}


PRICES = {"generated": "2026-12-14T16:50:00Z", "errors": ["Amundi: simbolo non trovato"], "fix": {},
          "series": [series(3000, id="lbma", name="Lingotto LBMA (€/oncia)", kind="lbma"),
                     series(70, id="ish", name="iShares Physical Gold (IE00)", kind="etc", start=5)]}
AGENT = {"generated": "2026-12-14T16:51:00Z", "grams": 10.0, "verdict": "ASPETTA",
         "reasons": ["costo totale +7,5% sull'oro (soglia 5,5%)"], "spot": {"eur_g": 112.86},
         "market": {"drawdown": 24.0, "vs_ma20": -1.2, "percentile": 3.0},
         "quotes": [{"dealer": "StoneX", "product": "10 g Perth", "total": 1213.6, "over_pct": 7.5, "loss_pct": None,
                     "shipping_known": True, "available": True},
                    {"dealer": "Italpreziosi", "product": "10 g", "total": 1244.45, "over_pct": 10.3, "loss_pct": 4.1,
                     "shipping_known": False, "available": False}],
         "errors": [{"dealer": "Intercoins", "product": "10 g", "error": "x"}],
         "history": [{"t": "2026-12-10T08:00:00Z", "verdict": "COMPRA"}, {"t": "2026-12-12T08:00:00Z", "verdict": "ASPETTA"}]}


class Perf(unittest.TestCase):
    def test_common_window_like_the_web_page(self):
        s = PRICES["series"]
        p = rm.performance(s, "y10", None)
        # finestra comune: dal giorno 5 (ETC piu' giovane) al giorno 19
        self.assertAlmostEqual(p["lbma"], (3019 / 3005 - 1) * 100)
        self.assertAlmostEqual(p["ish"], (84 / 70 - 1) * 100)   # dal giorno 5 (70) al giorno 19 (84)

    def test_no_data_and_short_series(self):
        self.assertEqual(rm.performance([], "y10", None), {})
        self.assertEqual(rm.performance([{"id": "a", "y10": [[1, 1.0]]}], "y10", None), {})


class Render(unittest.TestCase):
    def test_content(self):
        md = rm.render(PRICES, AGENT, NOW)
        for needle in ["## Agente: ASPETTA · 10 g", "- costo totale +7,5% sull'oro", "Ultimo segnale di acquisto: 2026-12-10",
                       "Oro 112,9 €/g", "24% sotto il massimo", "StoneX · 10 g Perth", "1.213,60 €", "+7,5%",
                       "(spedizione da verificare) (non disponibile)", "Non letti: Intercoins 10 g (x).",
                       "## Oro contro ETC", "| Periodo | LBMA | iShares |", "Scarto rispetto all'oro",
                       "### Ultimi 15 giorni", "Serie non lette: Amundi", "Non è una previsione"]:
            self.assertIn(needle, md)
        self.assertNotIn("non aggiornati", md)

    def test_stale_and_missing_data_warn(self):
        old = {**PRICES, "generated": "2026-12-01T00:00:00Z"}
        md = rm.render(old, None, NOW)
        self.assertIn("Dati di mercato non aggiornati", md)
        self.assertIn("Dati dell'agente non aggiornati o mancanti", md)

    def test_prices_missing_still_renders_agent(self):
        md = rm.render(None, AGENT, NOW)
        self.assertIn("Dati non disponibili.", md)
        self.assertIn("## Agente: ASPETTA", md)


class Log(unittest.TestCase):
    def test_one_row_per_day_updates_on_rerun(self):
        tmp = Path(tempfile.mkdtemp())
        p = rm.append_log(tmp, PRICES, AGENT)
        self.assertEqual(p.name, "2026-12.md")
        rm.append_log(tmp, PRICES, {**AGENT, "verdict": "COMPRA"})       # stesso giorno: aggiorna
        rows = [l for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("| 20")]
        self.assertEqual(len(rows), 1)
        self.assertIn("COMPRA", rows[0])
        self.assertIn("StoneX · 10 g Perth", rows[0])
        later = {**PRICES, "series": [series(3000, n=22, id="lbma", name="L", kind="lbma"), PRICES["series"][1]]}
        rm.append_log(tmp, later, AGENT)                                  # giorno nuovo: nuova riga
        rows = [l for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("| 20")]
        self.assertEqual([r.split("|")[1].strip() for r in rows], ["2026-12-20", "2026-12-22"])

    def test_main_writes_files_and_fails_without_data(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "p.json").write_text(json.dumps(PRICES), encoding="utf-8")
        (tmp / "a.json").write_text(json.dumps(AGENT), encoding="utf-8")
        args = ["--prices", str(tmp / "p.json"), "--agent", str(tmp / "a.json"), "--out", str(tmp / "ORO.md"),
                "--log-dir", str(tmp / "storico"), "--charts-dir", str(tmp / "grafici"), "--status", str(tmp / "s.json")]
        self.assertEqual(rm.main(args), 0)
        self.assertTrue((tmp / "ORO.md").read_text(encoding="utf-8").startswith("# Oro · aggiornato il"))
        self.assertEqual(rm.main(["--prices", str(tmp / "x"), "--agent", str(tmp / "y"), "--out", str(tmp / "N.md"),
                                  "--log-dir", str(tmp / "s2"), "--charts-dir", str(tmp / "g2")]), 1)
        self.assertFalse((tmp / "N.md").exists())


class ChartsInReport(unittest.TestCase):
    def test_images_embedded_and_svg_files_written(self):
        import xml.etree.ElementTree as ET
        tmp = Path(tempfile.mkdtemp())
        (tmp / "p.json").write_text(json.dumps(PRICES), encoding="utf-8")
        (tmp / "a.json").write_text(json.dumps(AGENT), encoding="utf-8")
        rc = rm.main(["--prices", str(tmp / "p.json"), "--agent", str(tmp / "a.json"), "--status", str(tmp / "none.json"),
                      "--out", str(tmp / "ORO.md"), "--log-dir", str(tmp / "storico"), "--charts-dir", str(tmp / "grafici")])
        self.assertEqual(rc, 0)
        md = (tmp / "ORO.md").read_text(encoding="utf-8")
        self.assertIn("## Grafici", md)
        self.assertIn("![Ultime 2 settimane: oro e lingotti](grafici/ultime-2-settimane.svg)", md)
        self.assertIn("![Ultimi 5 anni: oro e lingotti](grafici/ultimi-5-anni.svg)", md)
        for n in ("ultime-2-settimane.svg", "ultimi-5-anni.svg"):
            self.assertEqual(ET.parse(tmp / "grafici" / n).getroot().tag, "{http://www.w3.org/2000/svg}svg")

    def test_missing_prices_explains_why(self):
        status = {"errors": ["Storico dell'oro: nessuna fonte ha risposto"], "notes": ["LBMA: HTTPError: 403", "Stooq: solo 0 giorni"]}
        md = rm.render(None, AGENT, NOW, status)
        self.assertIn("Motivo dell'ultimo tentativo di lettura: Storico dell'oro: nessuna fonte ha risposto · LBMA: HTTPError: 403", md)
        self.assertNotIn("## Grafici", md)                                   # senza immagini passate non ne scrive


class RealRunFixes(unittest.TestCase):
    """Correzioni nate dall'ORO.md reale del 21/12: etichette oneste e confronti leggibili."""

    @staticmethod
    def prices(source="Yahoo oro/cambio", etc_days=400, gold_days=2000):
        base = (NOW.timestamp() // DAY) * DAY
        mk = lambda n, v0: [[int(base - (n - 1 - i) * DAY), v0 + i * 0.1] for i in range(n)]
        return {"generated": "2026-12-14T16:50:00Z", "errors": [], "series": [
            {"id": "lbma", "kind": "lbma", "name": "Oro, future in euro (€/oncia)", "short": "Oro", "source": source, "y10": mk(gold_days, 3000)},
            {"id": "ish", "kind": "etc", "name": "iShares Physical Gold (IE00)", "y10": mk(etc_days, 60)}]}

    def test_footer_and_note_name_the_real_gold_source(self):
        md = rm.render(self.prices(), AGENT, NOW)
        self.assertIn("Fonti: oro = future sull'oro in euro (Yahoo Finance)", md)
        self.assertNotIn("Fonti: LBMA", md)
        self.assertIn("Oro = future sull'oro in euro (Yahoo Finance).", md)
        self.assertIn("Attenzione: l'oro qui è future sull'oro in euro (Yahoo Finance), non il fixing LBMA", md)
        self.assertIn("| Periodo | Oro | iShares |", md)

    def test_no_warning_when_the_gold_is_really_lbma(self):
        md = rm.render(self.prices(source="LBMA"), AGENT, NOW)
        self.assertNotIn("Attenzione: l'oro qui è", md)
        self.assertIn("Fonti: oro = fixing LBMA PM in euro;", md)

    def test_young_series_limits_long_periods_and_label_says_so(self):
        md = rm.render(self.prices(etc_days=400), AGENT, NOW)          # l'ETC ha ~13 mesi di dati
        self.assertIn("| 1 mese |", md)
        self.assertNotIn("| 1 mese (dal", md)                          # il mese e' coperto da tutti
        self.assertIn("| 1 anno |", md)                                         # 400 giorni di ETC coprono 1 anno
        self.assertRegex(md, r"\| 5 anni \(dal \d\d/\d{4}\) \|")                    # ma non 5: la finestra parte dall'ETC
        self.assertNotIn("| 10 anni", md)                                          # stessa finestra dei 5 anni: niente doppione
        self.assertIn("Dati disponibili: Oro dal", md)

    def test_rows_without_any_data_are_dropped(self):
        md = rm.render(self.prices(), AGENT, NOW)
        self.assertNotIn("| 1 giorno |", md)

    def test_lowest_round_trip_loss_is_called_out(self):
        agent = {**AGENT, "quotes": [
            {"dealer": "S", "product": "Argor", "total": 1166.7, "over_pct": 6.5, "loss_pct": 10.5, "shipping_known": True, "available": True},
            {"dealer": "S", "product": "Green Gold", "total": 1174.9, "over_pct": 7.2, "loss_pct": 8.3, "shipping_known": True, "available": True},
            {"dealer": "X", "product": "esaurito", "total": 1100.0, "over_pct": 3.0, "loss_pct": 1.0, "shipping_known": True, "available": False}]}
        md = rm.render(PRICES, agent, NOW)
        self.assertIn("Minore perdita tra acquisto e rivendita: S · Green Gold, 8,3%", md)   # non l'esaurito, non l'Argor

    def test_no_loss_line_without_buyback(self):
        md = rm.render(PRICES, {**AGENT, "quotes": [{**AGENT["quotes"][0], "loss_pct": None}]}, NOW)
        self.assertNotIn("Minore perdita", md)


if __name__ == "__main__":
    unittest.main()
