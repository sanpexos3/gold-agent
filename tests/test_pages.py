"""Test offline della pagina di stato dell'agente (docs/agente.html + data/agent.json)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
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
