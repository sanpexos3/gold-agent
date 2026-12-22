#!/usr/bin/env python3
"""
fetch_prices.py - scarica il fixing LBMA e gli ETC sull'oro e scrive docs/data/prices.json.

Fonti gratuite, senza chiave:
  - LBMA Gold Price AM/PM in EUR (https://prices.lbma.org.uk/json/gold_pm.json): serie giornaliera.
  - Yahoo Finance (endpoint non ufficiale): ETC quotati in euro e oro spot intraday.
Gli ETC si indicano per ISIN in config.toml ([[etc]]); il simbolo si risolve da solo, oppure lo scrivi tu.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (compatible; gold-chart/1.0; uso personale)"}
PREFER = (".MI", ".DE", ".PA", ".AS", ".F", ".SG")  # borse preferite per la quotazione in euro
MIN_HISTORY = 250                                   # giorni minimi perche' una fonte dello storico sia accettata


def get_json(url, params=None, timeout=30, retries=3):
    for i in range(retries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout)
            if r.status_code == 429:
                time.sleep(2 * (i + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(1.5 * (i + 1))
    raise RuntimeError("troppe richieste (429)")


# ------------------------------------------------------------------ LBMA

def lbma(kind: str = "pm"):
    """[(timestamp UTC a mezzanotte, EUR/oncia)] dal fixing LBMA."""
    rows = get_json(f"https://prices.lbma.org.uk/json/gold_{kind}.json", timeout=90)
    out = []
    for r in rows:
        v = r.get("v") or []
        if len(v) > 2 and v[2]:
            d = datetime.strptime(r["d"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            out.append((int(d.timestamp()), float(v[2])))
    return sorted(out)


# ------------------------------------------------------------------ Yahoo

def yahoo(symbol: str, rng: str, interval: str):
    j = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                 {"range": rng, "interval": interval})
    res = ((j.get("chart") or {}).get("result") or [None])[0]
    if not res:
        raise ValueError(f"nessun dato per {symbol}")
    closes = res["indicators"]["quote"][0].get("close") or []
    pts = [(int(t), float(c)) for t, c in zip(res.get("timestamp") or [], closes) if c is not None]
    return pts, res.get("meta") or {}


def to_day(pts, meta):
    """Barre giornaliere -> (mezzanotte UTC della data di borsa, chiusura), una per giorno."""
    off = int(meta.get("gmtoffset", 0))
    out = {}
    for t, v in pts:
        d = datetime.fromtimestamp(t + off, timezone.utc)
        out[int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())] = v
    return sorted(out.items())


def resolve_all(isin: str, name: str = ""):
    """Simboli Yahoo in EUR con prezzi veri per un ISIN (poi per nome), in ordine di preferenza."""
    seen, out = set(), []
    for q in (isin, name.split(" (")[0]):
        if not q:
            continue
        try:
            j = get_json("https://query2.finance.yahoo.com/v1/finance/search", {"q": q, "quotesCount": 10, "newsCount": 0})
        except Exception:
            continue
        cands = [x["symbol"] for x in j.get("quotes", []) if x.get("symbol") and x["symbol"] not in seen]
        cands.sort(key=lambda s: next((i for i, p in enumerate(PREFER) if s.endswith(p)), 99))
        for s in cands:
            seen.add(s)
            try:
                pts, meta = yahoo(s, "5d", "1d")
                if meta.get("currency") == "EUR" and len(pts) >= 3:
                    out.append(s)
            except Exception:
                continue
    return out


def resolve(isin: str, name: str = ""):
    r = resolve_all(isin, name)
    return r[0] if r else None


def spot_intraday():
    """Oro spot in EUR/oncia, barre da 5 minuti dell'ultima sessione."""
    gold, _ = yahoo("GC=F", "1d", "5m")          # future in USD / cambio EUR/USD
    fx, _ = yahoo("EURUSD=X", "1d", "5m")
    fxm, last, out = dict(fx), None, []
    for t, g in gold:
        last = fxm.get(t, last)
        if last:
            out.append((t, g / last))
    return out


def lbma_fix_today():
    """Ultimi fixing AM e PM disponibili (EUR/oncia) e relativi orari UTC."""
    res = {}
    for kind, hh, mm in (("am", 10, 30), ("pm", 15, 0)):
        try:
            ts, v = lbma(kind)[-1]
            day = datetime.fromtimestamp(ts, timezone.utc)
            local = datetime(day.year, day.month, day.day, hh, mm, tzinfo=ZoneInfo("Europe/London"))
            res[kind] = {"t": int(local.timestamp()), "v": v, "date": day.strftime("%Y-%m-%d")}
        except Exception:
            pass
    return res


# ------------------------------------------------------------------ storico dell'oro con fonti di riserva

def _ts_day(d: str) -> int:
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def _src_lbma():
    return lbma("pm")[-2700:]


def _src_yahoo_futures():
    g, gm = yahoo("GC=F", "10y", "1d")
    f, fm = yahoo("EURUSD=X", "10y", "1d")
    gd, fd = dict(to_day(g, gm)), dict(to_day(f, fm))
    return [(t, gd[t] / fd[t]) for t in sorted(gd) if t in fd]


def _src_stooq():
    def closes(sym):
        txt = requests.get(f"https://stooq.com/q/d/l/?s={sym}&i=d", headers=UA, timeout=30).text
        out = {}
        for r in csv.DictReader(txt.splitlines()):
            try:
                out[r["Date"]] = float(r["Close"])
            except (KeyError, ValueError, TypeError):
                continue
        return out
    xau, fx = closes("xauusd"), closes("eurusd")
    return [(_ts_day(d), xau[d] / fx[d]) for d in sorted(xau) if d in fx]


def _src_dbnomics():
    j = get_json("https://api.db.nomics.world/v22/series/LBMA/gold_D/gold_D_EUR_PM",
                 {"observations": 1, "format": "json"})
    doc = j["series"]["docs"][0]
    return [(_ts_day(p), float(v)) for p, v in zip(doc["period"], doc["value"]) if isinstance(v, (int, float))]


SOURCES = (("LBMA", _src_lbma), ("Yahoo oro/cambio", _src_yahoo_futures), ("Stooq", _src_stooq),
           ("DBnomics", _src_dbnomics))
# nome mostrato nei grafici: dice la fonte vera (il fixing LBMA risponde 403 dai server di GitHub)
GOLD_NAMES = {"LBMA": ("Lingotto LBMA (€/oncia)", "LBMA"), "DBnomics": ("Lingotto LBMA via DBnomics (€/oncia)", "LBMA"),
              "Yahoo oro/cambio": ("Oro, future in euro (€/oncia)", "Oro"), "Stooq": ("Oro spot in euro (€/oncia)", "Oro")}


def gold_daily():
    """Oro in EUR/oncia, un punto al giorno. Prova le fonti in ordine. Ritorna (punti, fonte, note)."""
    notes = []
    for name, fn in SOURCES:
        try:
            pts = clean(fn())
            if len(pts) >= MIN_HISTORY:
                return pts, name, notes
            notes.append(f"{name}: solo {len(pts)} giorni")
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__}: {e}"[:140])
    return [], "", notes


# ------------------------------------------------------------------ assemblaggio

def clean(pts):
    """Tempi crescenti e unici, valori arrotondati: richiesto dal grafico."""
    seen = {}
    for t, v in pts:
        seen[int(t)] = round(float(v), 4)
    return [[t, v] for t, v in sorted(seen.items())]


def build(cfg: dict) -> dict:
    series, errors = [], []
    pts, src, notes = gold_daily()
    if pts:
        gname, short = GOLD_NAMES.get(src, (f"Oro ({src}, €/oncia)", "Oro"))
        series.append({"id": "lbma", "name": gname, "short": short, "kind": "lbma", "unit": "€/oz", "source": src,
                       "d1_note": "Intraday: oro spot. L’LBMA pubblica solo due fixing al giorno.",
                       "y10": pts[-2700:], "d1": []})
        try:
            series[0]["d1"] = clean(spot_intraday())
        except Exception as e:
            errors.append(f"Oro spot intraday: {e}")
    else:
        errors.append("Storico dell'oro: nessuna fonte ha risposto")
    for e in cfg.get("etc", []):
        try:
            syms = [e["symbol"]] if e.get("symbol") else resolve_all(e["isin"], e.get("name", ""))
            if not syms:
                raise ValueError("simbolo in euro non trovato: scrivilo in config.toml")
            tried, found = [], None
            for sym in syms:                       # il primo simbolo con una storia vera (non una quotazione appena nata)
                try:
                    d, meta = yahoo(sym, "10y", "1d")
                    days = clean(to_day(d, meta))
                except Exception as ex:
                    tried.append(f"{sym}: {ex}")
                    continue
                if len(days) >= 100:
                    found = (sym, meta, days)
                    break
                tried.append(f"{sym}: solo {len(days)} giorni di prezzi")
            if not found:
                raise ValueError("; ".join(tried))
            sym, meta, days = found
            try:
                d1, _ = yahoo(sym, "1d", "5m")
            except Exception:
                d1 = []
            series.append({"id": e["id"], "name": e["name"], "kind": "etc", "isin": e.get("isin", ""),
                           "symbol": sym, "ter": e.get("ter"), "unit": meta.get("currency") or "EUR",
                           "y10": days, "d1": clean(d1)})
        except Exception as ex:
            errors.append(f"{e.get('name', e.get('id'))}: {ex}")
    return {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fix": lbma_fix_today(), "series": series, "errors": errors, "notes": notes}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--out", default=str(ROOT / "docs" / "data" / "prices.json"))
    args = ap.parse_args(argv)
    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    data = build(cfg)
    usable = [s for s in data["series"] if len(s["y10"]) > 1]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)   # diagnostica sempre scritta, anche se tutto fallisce
    (out.parent / "prices_status.json").write_text(json.dumps(
        {"generated": data["generated"], "ok": bool(usable), "errors": data["errors"], "notes": data.get("notes", [])},
        ensure_ascii=False), encoding="utf-8")
    for n in data.get("notes", []):
        print("  nota:", n, file=sys.stderr)
    for s in data["series"]:
        print(f"{s['id']:>10}: {len(s['y10'])} giorni, {len(s['d1'])} punti intraday" + (f", simbolo {s['symbol']}" if s.get("symbol") else ""))
    for err in data["errors"]:
        print("  !", err, file=sys.stderr)
    if not usable:
        print("Nessuna serie utilizzabile: non scrivo il file.", file=sys.stderr)
        return 1
    out.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    print(f"Scritto {out} ({out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
