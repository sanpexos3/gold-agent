#!/usr/bin/env python3
"""
report_md.py - scrive ORO.md (ultimo aggiornamento) e storico/AAAA-MM.md (una riga per giorno).

Legge docs/data/prices.json (fetch_prices.py) e docs/data/agent.json (gold_agent.py --pages).
Si legge direttamente su GitHub, anche da telefono e anche in un repository privato.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import charts  # noqa: E402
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
    return s.get("short") or ("LBMA" if s.get("kind") == "lbma" else s["name"].split()[0])


def age_hours(stamp, now):
    try:
        return (now - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 3600
    except Exception:
        return None


GOLD_SOURCE = {"LBMA": "fixing LBMA PM in euro", "DBnomics": "fixing LBMA PM in euro (via DBnomics)",
               "Yahoo oro/cambio": "future sull'oro in euro (Yahoo Finance)", "Stooq": "oro spot in euro (Stooq)"}


def performance(series, key, days, window=False):
    """Come la pagina web: intervallo comune alle serie, variazione % dal primo punto comune.
    Con window=True ritorna anche (inizio, fine) della finestra comune."""
    arrs = []
    for s in series:
        a = s.get(key) or []
        if days and a:
            lim = a[-1][0] - days * 86400
            a = [p for p in a if p[0] >= lim]
        if len(a) > 1:
            arrs.append((s, a))
    if not arrs:
        return ({}, None, None) if window else {}
    start, end = max(a[0][0] for _, a in arrs), min(a[-1][0] for _, a in arrs)
    out = {}
    for s, a in arrs:
        a = [p for p in a if start <= p[0] <= end]
        if len(a) > 1:
            out[s["id"]] = (a[-1][1] / a[0][1] - 1) * 100
    return (out, start, end) if window else out


def ship_cell(known, amount):
    return "?" if not known else eur(amount)


def tilde(src, text):
    """'~' davanti ai valori stimati (il sito non pubblica il riacquisto)."""
    return "~" + text if src == "stima" and text != "–" else text


COST_LEGEND = ("Perdita = totale pagato (spedizione inclusa) meno riacquisto al netto dei costi di rivendita, in % del totale. "
               "~ = stima: il sito non pubblica il riacquisto. ? = spedizione non verificata, non inclusa nel totale.")


def table(head, rows, align=None):
    align = align or ["---"] + ["---:"] * (len(head) - 1)
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join(align) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def bars_section(agent):
    """Lingotti da 10 g e 20 g: prezzi dei rivenditori registrati dall'agente, con premio sull'oro e confronto."""
    bars, sp = (agent or {}).get("bars") or [], ((agent or {}).get("spot") or {}).get("eur_g")
    out = []
    for g in (10, 20):
        ss = [b for b in bars if b["grams"] == g and b["points"]]
        if not ss:
            continue
        if not out:
            out += ["", "## Lingotti 10 g e 20 g: Orovilla contro Italpreziosi", "",
                    "Prezzi di listino (spedizione esclusa) registrati dall'agente. I prezzi passati dei rivenditori non sono "
                    "recuperabili: lo storico parte dal primo giorno di registrazione."]
        out += ["", f"### Lingotto da {g} g", ""]
        rows = []
        for b in sorted(ss, key=lambda b: b["points"][-1][1]):
            p = b["points"][-1] + [None] * 8                       # punti vecchi: campi mancanti = sconosciuti
            t, price, spot = p[:3]
            ship, bb, sell, src, shk = p[3] or 0.0, p[4], p[5] or 0.0, p[6] or "", p[7]
            ref = spot or sp
            net = bb - sell if bb else None
            total = price + ship
            rows.append([f"{b['dealer']} · {b['product']}", eur(price), ship_cell(shk != 0 and p[3] is not None, ship),
                         tilde(src, eur(net) if net is not None else "–"),
                         tilde(src, pct((total - net) / total * 100, False) if net is not None else "–"),
                         pct((price / (ref * g) - 1) * 100) if ref else "–", day(t)[:5]])
        out.append(table(["Rivenditore", "Prezzo", "Sped.", "Riacq. netto", "Perdita", "Sull'oro", "Letto il"], rows,
                         ["---", "---:", "---:", "---:", "---:", "---:", "---:"]))
        if any(r[3] != "–" for r in rows):
            out += ["", "Perdita, ~ e ? come nella tabella delle offerte: vedi la legenda sopra."]
        last = {b["dealer"]: b["points"][-1][1] for b in ss}
        if "Orovilla" in last and "Italpreziosi" in last:
            d = last["Orovilla"] - last["Italpreziosi"]
            out += ["", f"Orovilla contro Italpreziosi: {eur(last['Orovilla'])} contro {eur(last['Italpreziosi'])}, "
                        f"differenza {'+' if d > 0 else ''}{eur(d)} ({pct((last['Orovilla'] / last['Italpreziosi'] - 1) * 100)})."]
        days = {}
        for b in ss:
            for p in b["points"]:
                days.setdefault(iso_day(p[0]), {})[b["dealer"]] = (p[1], p[2])
        keys = sorted(days)[-7:]
        if len(keys) > 1:
            names = sorted({b["dealer"] for b in ss})
            rows = []
            for k in reversed(keys):
                spots = [v[1] for v in days[k].values() if v[1]]
                rows.append([k] + [eur(days[k][n][0]) if n in days[k] else "–" for n in names] + [eur(spots[0] * g) if spots else "–"])
            out += ["", "Ultimi giorni registrati (Oro = valore dell'oro contenuto, a prezzo spot):", "",
                    table(["Data"] + names + ["Oro"], rows)]
    return out


def render(prices, agent, now, status=None, images=()):
    out = [f"# Oro · aggiornato il {now.astimezone().strftime('%d/%m/%Y alle %H:%M')}",
           "", "> Non è una previsione né un consiglio finanziario. Controlla sempre prezzo, spedizione e riacquisto sul sito."]
    for name, d in (("di mercato", prices), ("dell'agente", agent)):
        h = age_hours(d["generated"], now) if d else None
        if d is None or h is None or h > STALE_HOURS:
            out += ["", f"⚠ **Dati {name} non aggiornati o mancanti** (ultimo: {d['generated'] if d else 'nessuno'})."]
    if prices is None and status:
        why = (status.get("errors") or []) + (status.get("notes") or [])
        out += ["", "Motivo dell'ultimo tentativo di lettura: " + (" · ".join(why) if why else "non indicato") + "."]
    if images:
        out += ["", "## Grafici", ""] + [f"![{alt}]({path})" for alt, path in images]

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
                src = q.get("buyback_src", "")
                rows.append([str(i), f"{q['dealer']} · {q['product']}" + ("" if q["available"] else " (non disponibile)"),
                             eur(q["total"]), ship_cell(q.get("shipping_known", True), q.get("shipping", 0)),
                             tilde(src, eur(q["net_buyback"]) if q.get("net_buyback") is not None else "–"),
                             tilde(src, pct(q["loss_pct"], False)), pct(q["over_pct"])])
            out.append(table(["#", "Rivenditore", "Totale", "Sped.", "Riacq. netto", "Perdita", "Sull'oro"], rows,
                             ["---:", "---", "---:", "---:", "---:", "---:", "---:"]))
            out += ["", COST_LEGEND]
            if agent.get("dealer_notes"):
                out += ["", "Costi di spedizione e rivendita, dai siti dei rivenditori:", ""]
                out += [f"- **{name}**: {text}" for name, text in agent["dealer_notes"].items()]
        else:
            out.append("Nessun prezzo letto.")
        rt = [q for q in agent["quotes"] if q.get("loss_pct") is not None and q["available"]]
        if rt:
            b = min(rt, key=lambda q: q["loss_pct"])
            out += ["", f"Minore perdita tra acquisto e rivendita: {b['dealer']} · {b['product']}, "
                        f"{tilde(b.get('buyback_src'), pct(b['loss_pct'], False))}"
                        + (" (stima)" if b.get("buyback_src") == "stima" else "") + "."]
        if agent["errors"]:
            out += ["", "Non letti: " + "; ".join(
                f"{e['dealer']} {e['product']}" + (f" ({e['error'][:80]})" if e.get("error") else "") for e in agent["errors"]) + "."]
        out += bars_section(agent)

    if prices and prices.get("series"):
        series = [s for s in prices["series"] if s.get("kind") == "lbma" or len(s.get("y10", [])) > 1]   # niente colonne vuote
        lbs = next((s for s in series if s.get("kind") == "lbma"), None)
        out += ["", "## Oro contro ETC", "",
                "Variazione nel periodo, calcolata nell'intervallo comune alle serie."
                + (f" Oro = {GOLD_SOURCE.get(lbs.get('source')) or lbs['name'].split(' (')[0].lower()}." if lbs else ""), ""]
        head = ["Periodo"] + [label(s) for s in series]
        lastt = max((s["y10"][-1][0] for s in series if s.get("y10")), default=0)
        perf, seen = [], set()
        for n, k, d in PERIODS:
            p, start, _ = performance(series, k, d, window=True)
            if not p:
                continue                                                     # niente righe vuote (es. 1 giorno di domenica)
            if k == "y10" and start in seen:
                continue                                                     # stessa finestra di un periodo piu' corto: sarebbe un doppione
            seen.add(start)
            asked = lastt - (d or 3650) * 86400
            late = k == "y10" and start is not None and start - asked > 14 * 86400   # una serie parte piu' tardi del periodo
            perf.append((n + (f" (dal {datetime.fromtimestamp(start, timezone.utc).strftime('%m/%Y')})" if late else ""), p))
        out.append(table(head, [[n] + [pct(p.get(s["id"])) for s in series] for n, p in perf]))
        firsts = ", ".join(f"{label(s)} dal {datetime.fromtimestamp(s['y10'][0][0], timezone.utc).strftime('%m/%Y')}"
                           for s in series if s.get("y10"))
        out += ["", f"Dati disponibili: {firsts}. Se un periodo mostra «dal mm/aaaa», la serie più giovane limita il confronto."]
        etcs = [s for s in series if s.get("kind") != "lbma"]
        if etcs and lbs:
            out += ["", "Scarto rispetto all'oro, in punti percentuali:", ""]
            rows = []
            for n, p in perf:
                base = p.get("lbma")
                rows.append([n] + [(num(p[s["id"]] - base, 1, True) if base is not None and s["id"] in p else "–") for s in etcs])
            out.append(table(["Periodo"] + [label(s) for s in etcs], rows))
            if lbs.get("source") in ("Yahoo oro/cambio", "Stooq"):
                out += ["", "Attenzione: l'oro qui è " + GOLD_SOURCE[lbs["source"]] + ", non il fixing LBMA. Su periodi brevi lo scarto "
                        "dipende da orari di chiusura e cambio di contratto, non dai costi dell'ETC (il TER è circa 0,1% l'anno): "
                        "contano solo gli scarti su più anni."]
        lb = next((s for s in series if s.get("kind") == "lbma"), None)
        if lb and len(lb["y10"]) > 1:
            out += ["", "### Ultimi 15 giorni", "", "Oro in €/g: " + (GOLD_SOURCE.get(lb.get("source")) or lb["name"].split(" (")[0].lower()) + ". ETC: chiusura in euro.", ""]
            maps = {s["id"]: dict((p[0], p[1]) for p in s["y10"]) for s in etcs}
            rows = [[day(t), num(v / OZ, 2)] + [num(maps[s["id"]][t], 2) if t in maps[s["id"]] else "–" for s in etcs]
                    for t, v in reversed(lb["y10"][-15:])]
            out.append(table(["Data", label(lb) + " €/g"] + [label(s) for s in etcs], rows))
        if prices.get("errors"):
            out += ["", "Serie non lette: " + "; ".join(prices["errors"]) + "."]
    else:
        out += ["", "## Oro contro ETC", "", "Dati non disponibili."]
    src = next((s.get("source") for s in (prices or {}).get("series", []) if s.get("kind") == "lbma"), None)
    out += ["", "---", f"Fonti: oro = {GOLD_SOURCE.get(src, 'n/d')}; ETC = Yahoo Finance (quotazioni ritardate); "
            "prezzi dei rivenditori letti dall'agente. Generato da GitHub Actions."]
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
    ap.add_argument("--status", default=str(ROOT / "docs" / "data" / "prices_status.json"))
    ap.add_argument("--charts-dir", default=str(ROOT / "grafici"))
    ap.add_argument("--out", default=str(ROOT / "ORO.md"))
    ap.add_argument("--log-dir", default=str(ROOT / "storico"))
    args = ap.parse_args(argv)
    prices, agent = load(Path(args.prices)), load(Path(args.agent))
    if not prices and not agent:
        print("Nessun dato da riportare: non scrivo ORO.md.", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    cdir = Path(args.charts_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    now_ts = int(now.timestamp())
    files = [("ultime-2-settimane.svg", "Ultime 2 settimane: oro e lingotti", charts.two_weeks_chart),
             ("ultimi-5-anni.svg", "Ultimi 5 anni: oro e lingotti", charts.five_year_chart)]
    images = []
    for name, alt, fn in files:
        (cdir / name).write_text(fn(prices, agent, now_ts), encoding="utf-8")
        images.append((alt, os.path.relpath(cdir / name, Path(args.out).resolve().parent).replace(os.sep, "/")))
    Path(args.out).write_text(render(prices, agent, now, load(Path(args.status)), images), encoding="utf-8")
    p = append_log(Path(args.log_dir), prices, agent)
    print(f"Scritti {args.out} e {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
