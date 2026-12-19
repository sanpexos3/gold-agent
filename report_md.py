#!/usr/bin/env python3
"""
report_md.py - scrive ORO.md (ultimo aggiornamento) e storico/AAAA-MM.md (una riga per giorno).

Legge docs/data/prices.json (fetch_prices.py) e docs/data/agent.json (gold_agent.py --pages).
Si legge direttamente su GitHub, anche da telefono e anche in un repository privato.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OZ = 31.1034768
PERIODS = [("1 giorno", "d1", None), ("1 mese", "y10", 31), ("3 mesi", "y10", 92),
           ("1 anno", "y10", 365), ("5 anni", "y10", 1826), ("10 anni", "y10", None)]
STALE_HOURS = 36


def load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def num(x, nd=1, sign=False):
    return (f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}").replace(".", ",")


def eur(x):
    return "–" if x is None else f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def pct(x, sign=True):
    return "–" if x is None else num(x, 1, sign) + "%"


def day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d/%m/%Y")


def iso_day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def label(s):
    return "LBMA" if s.get("kind") == "lbma" else s["name"].split()[0]


def age_hours(stamp, now):
    try:
        return (now - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 3600
    except Exception:
        return None


def performance(series, key, days):
    """Come la pagina web: intervallo comune alle serie, variazione % dal primo punto comune."""
    arrs = []
    for s in series:
        a = s.get(key) or []
        if days and a:
            lim = a[-1][0] - days * 86400
            a = [p for p in a if p[0] >= lim]
        if len(a) > 1:
            arrs.append((s, a))
    if not arrs:
        return {}
    start, end = max(a[0][0] for _, a in arrs), min(a[-1][0] for _, a in arrs)
    out = {}
    for s, a in arrs:
        a = [p for p in a if start <= p[0] <= end]
        if len(a) > 1:
            out[s["id"]] = (a[-1][1] / a[0][1] - 1) * 100
    return out


def table(head, rows, align=None):
    align = align or ["---"] + ["---:"] * (len(head) - 1)
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join(align) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def render(prices, agent, now):
    out = [f"# Oro · aggiornato il {now.astimezone().strftime('%d/%m/%Y alle %H:%M')}",
           "", "> Non è una previsione né un consiglio finanziario. Controlla sempre prezzo, spedizione e riacquisto sul sito."]
    for name, d in (("di mercato", prices), ("dell'agente", agent)):
        h = age_hours(d["generated"], now) if d else None
        if d is None or h is None or h > STALE_HOURS:
            out += ["", f"⚠ **Dati {name} non aggiornati o mancanti** (ultimo: {d['generated'] if d else 'nessuno'})."]

    if agent:
        buy = next((r for r in reversed(agent.get("history", [])) if str(r.get("verdict", "")).startswith("COMPRA")), None)
        out += ["", f"## Agente: {agent['verdict']} · {agent['grams']:g} g", ""]
        out += [f"- {r}" for r in agent["reasons"]]
        out += ["", "Ultimo segnale di acquisto: " + (buy["t"][:10] if buy else "nessuno finora") + "."]
        m, sp = agent.get("market"), agent["spot"]["eur_g"]
        bits = [f"Oro {num(sp)} €/g" if sp else "Oro n/d"]
        if m:
            bits += [f"{num(m['drawdown'], 0)}% sotto il massimo a 52 settimane",
                     f"{pct(m['vs_ma20'])} rispetto alla media a 20 giorni", f"percentile {num(m['percentile'], 0)}°"]
        out += ["", " · ".join(bits), "", f"## Migliori offerte · lingotto da {agent['grams']:g} g", ""]
        if agent["quotes"]:
            rows = []
            for i, q in enumerate(agent["quotes"], 1):
                note = ("" if q["shipping_known"] else " (spedizione da verificare)") + ("" if q["available"] else " (non disponibile)")
                rows.append([str(i), f"{q['dealer']} · {q['product']}{note}", eur(q["total"]), pct(q["over_pct"]),
                             pct(q["loss_pct"], False)])
            out.append(table(["#", "Rivenditore", "Totale", "Sull'oro", "Perdita imm."], rows, ["---:", "---", "---:", "---:", "---:"]))
        else:
            out.append("Nessun prezzo letto.")
        if agent["errors"]:
            out += ["", "Non letti: " + ", ".join(f"{e['dealer']} {e['product']}" for e in agent["errors"]) + "."]

    if prices and prices.get("series"):
        series = prices["series"]
        out += ["", "## Lingotto LBMA contro ETC", "", "Variazione nel periodo, calcolata nell'intervallo comune alle serie.", ""]
        head = ["Periodo"] + [label(s) for s in series]
        perf = [(n, performance(series, k, d)) for n, k, d in PERIODS]
        out.append(table(head, [[n] + [pct(p.get(s["id"])) for s in series] for n, p in perf]))
        etcs = [s for s in series if s.get("kind") != "lbma"]
        if etcs and any(s.get("kind") == "lbma" for s in series):
            out += ["", "Scarto rispetto all'LBMA, in punti percentuali (il costo di tenere l'ETC):", ""]
            rows = []
            for n, p in perf:
                base = p.get("lbma")
                rows.append([n] + [(num(p[s["id"]] - base, 1, True) if base is not None and s["id"] in p else "–") for s in etcs])
            out.append(table(["Periodo"] + [label(s) for s in etcs], rows))
        lb = next((s for s in series if s.get("kind") == "lbma"), None)
        if lb and len(lb["y10"]) > 1:
            out += ["", "### Ultimi 15 giorni", "", "Fixing LBMA PM in €/g e chiusura degli ETC in euro.", ""]
            maps = {s["id"]: dict((p[0], p[1]) for p in s["y10"]) for s in etcs}
            rows = [[day(t), num(v / OZ, 2)] + [num(maps[s["id"]][t], 2) if t in maps[s["id"]] else "–" for s in etcs]
                    for t, v in reversed(lb["y10"][-15:])]
            out.append(table(["Data", "LBMA €/g"] + [label(s) for s in etcs], rows))
        if prices.get("errors"):
            out += ["", "Serie non lette: " + "; ".join(prices["errors"]) + "."]
    else:
        out += ["", "## Lingotto LBMA contro ETC", "", "Dati non disponibili."]
    out += ["", "---", "Fonti: LBMA (fixing PM in euro), Yahoo Finance (quotazioni ritardate), prezzi dei rivenditori letti dall'agente. "
            "Generato da GitHub Actions."]
    return "\n".join(out) + "\n"


def log_row(prices, agent):
    lb = next((s for s in (prices or {}).get("series", []) if s.get("kind") == "lbma" and s.get("y10")), None)
    t = lb["y10"][-1][0] if lb else int(datetime.now(timezone.utc).timestamp())
    best = next((q for q in (agent or {}).get("quotes", []) if q["available"]), None)
    cells = [iso_day(t), num(lb["y10"][-1][1] / OZ, 2) if lb else "–", (agent or {}).get("verdict", "–"),
             f"{best['dealer']} · {best['product']}" if best else "–", pct(best["over_pct"]) if best else "–"]
    return iso_day(t), "| " + " | ".join(cells) + " |"


def append_log(folder: Path, prices, agent):
    """Una riga per giorno in storico/AAAA-MM.md; rilanciare lo stesso giorno aggiorna la riga."""
    date, row = log_row(prices, agent)
    path = folder / f"{date[:7]}.md"
    head = [f"# Storico {date[:7]}", "", "| Data | LBMA €/g | Verdetto | Miglior offerta | Sull'oro |", "|---|---:|---|---|---:|"]
    rows = []
    if path.exists():
        rows = [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("| 20")]
    rows = sorted([l for l in rows if not l.startswith(f"| {date} |")] + [row])
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(head + rows) + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--prices", default=str(ROOT / "docs" / "data" / "prices.json"))
    ap.add_argument("--agent", default=str(ROOT / "docs" / "data" / "agent.json"))
    ap.add_argument("--out", default=str(ROOT / "ORO.md"))
    ap.add_argument("--log-dir", default=str(ROOT / "storico"))
    args = ap.parse_args(argv)
    prices, agent = load(Path(args.prices)), load(Path(args.agent))
    if not prices and not agent:
        print("Nessun dato da riportare: non scrivo ORO.md.", file=sys.stderr)
        return 1
    Path(args.out).write_text(render(prices, agent, datetime.now(timezone.utc)), encoding="utf-8")
    p = append_log(Path(args.log_dir), prices, agent)
    print(f"Scritti {args.out} e {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
