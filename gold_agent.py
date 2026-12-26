#!/usr/bin/env python3
"""
gold_agent.py - confronta i lingotti d'oro online e segnala quando conviene comprare.

NON prevede il prezzo dell'oro. Applica regole trasparenti (config.toml) a due cose:
  1) il costo reale di ogni rivenditore (prezzo + spedizione rispetto all'oro contenuto);
  2) se l'oro e' "caro" o "scontato" rispetto alla sua storia recente (medie mobili, massimo a 52 settimane).

Uso:  python gold_agent.py            # stampa il report
      python gold_agent.py --pages    # aggiorna anche docs/data/agent.json, letto da docs/agente.html
      python gold_agent.py --notify   # facoltativo: invia anche un messaggio Telegram quando c'e' un segnale
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import sys
import tomllib
from dataclasses import dataclass
from datetime import date, datetime, timezone
from html import unescape
from pathlib import Path

import requests

OZ = 31.1034768  # grammi per oncia troy
UA = "Mozilla/5.0 (compatible; gold-agent/1.0; uso personale)"
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
QUOTE_FIELDS = ["ts_utc", "dealer", "product", "grams", "price", "shipping", "spot_eur_g", "available", "buyback",
                "sell_cost", "buyback_src", "ship_known"]
HIST_FIELDS = ["ts_utc", "spot_eur_g", "ma20", "ma50", "ma200", "high252",
               "best_dealer", "best_total_eur", "best_over_pct", "verdict"]


# ------------------------------------------------------------------ utilita'

def http_get(url: str, timeout: int = 25) -> requests.Response:
    r = requests.get(url, timeout=timeout,
                     headers={"User-Agent": UA, "Accept-Language": "it-IT,it;q=0.9,en;q=0.5"})
    r.raise_for_status()
    return r


def parse_eur(s: str) -> float:
    """'1.244,45' -> 1244.45 ; '1244.45' -> 1244.45"""
    s = s.strip().replace("\xa0", "").replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return float(s)


def eur(x: float) -> str:
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def num(x: float, nd: int = 1, sign: bool = False) -> str:
    """Numero con la virgola decimale: 5.26 -> '5,3' ; con sign=True '+5,3'."""
    return (f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}").replace(".", ",")


def html_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html)
    text = unescape(re.sub(r"(?s)<[^>]+>", " ", html))
    return re.sub(r"\s+", " ", text).strip()


def _ld_offers(node):
    """Scorre il JSON-LD e restituisce (prezzo, disponibilita') di ogni offerta."""
    if isinstance(node, list):
        for x in node:
            yield from _ld_offers(x)
    elif isinstance(node, dict):
        offers = node.get("offers")
        for o in (offers if isinstance(offers, list) else [offers]):
            if isinstance(o, dict):
                for k in ("price", "lowPrice"):
                    if o.get(k) not in (None, ""):
                        yield str(o[k]), str(o.get("availability", ""))
        for v in node.values():
            if isinstance(v, (list, dict)):
                yield from _ld_offers(v)


def generic_price(html: str):
    """Cerca il prezzo in JSON-LD, meta tag o microdata. Ritorna (prezzo|None, disponibile)."""
    for m in re.finditer(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        for price, avail in _ld_offers(data):
            try:
                return parse_eur(price), "outofstock" not in avail.lower()
            except ValueError:
                continue
    for m in re.finditer(r"(?is)<meta\s+([^>]+?)/?>", html):
        attrs = {k.lower(): v for k, v in re.findall(r'([\w:-]+)\s*=\s*["\']([^"\']*)["\']', m.group(1))}
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key in ("product:price:amount", "og:price:amount", "price") and attrs.get("content"):
            try:
                return parse_eur(attrs["content"]), True
            except ValueError:
                pass
    m = re.search(r'(?is)itemprop=["\']price["\'][^>]*content=["\']([\d.,]+)["\']', html)
    if m:
        return parse_eur(m.group(1)), True
    return None, True


# ------------------------------------------------------------------ rivenditori

@dataclass
class Quote:
    dealer: str
    product: str
    grams: float
    price: float | None = None
    shipping: float = 0.0
    shipping_known: bool = True
    premium_eur: float | None = None   # premio dichiarato dal sito (se c'e')
    buyback: float | None = None       # quanto paga il rivenditore per riprendersi il lingotto
    buyback_src: str = ""              # "sito" = prezzo pubblicato; "stima" = calcolato da noi
    sell_cost: float = 0.0             # costo fisso per rivendere (corriere di ritiro, spedizione di ritorno)
    sell_cost_estimated: bool = False
    available: bool = True
    error: str = ""

    @property
    def total(self) -> float | None:
        return None if self.price is None else self.price + self.shipping

    @property
    def net_buyback(self) -> float | None:
        return None if self.buyback is None else self.buyback - self.sell_cost

    @property
    def loss_pct(self) -> float | None:
        """Perdita se rivendi subito: totale pagato (spedizione inclusa) contro riacquisto al netto dei costi di rivendita."""
        if self.total is None or self.net_buyback is None:
            return None
        return (self.total - self.net_buyback) / self.total * 100


def shipping_cost(d: dict, price: float) -> float:
    tiers = d.get("shipping_tiers")          # [[da_prezzo, costo], ...]: vale l'ultimo scaglione raggiunto
    if tiers:
        cost = float(d.get("shipping_flat", 0))
        for start, c in tiers:
            if price >= float(start):
                cost = float(c)
        return cost
    free_above = d.get("shipping_free_above")
    return 0.0 if (free_above is not None and price >= float(free_above)) else float(d.get("shipping_flat", 0))


def fetch_quote(d: dict, spot: float | None = None, cache: dict | None = None) -> Quote:
    q = Quote(d["name"], d.get("product", ""), float(d["grams"]),
              shipping_known=bool(d.get("shipping_known", True)))

    def page(url):                           # una sola richiesta per indirizzo in ogni giro
        if cache is not None and url in cache:
            return cache[url]
        html = http_get(url).text
        if cache is not None:
            cache[url] = html
        return html

    try:
        if "price" in d:  # preventivo manuale (es. negozio sotto casa)
            q.price = float(d["price"])
            q.buyback = float(d["buyback"]) if d.get("buyback") else None
        else:
            html = page(d["url"])
            text = html_text(html)
            main = text.split(d["text_until"])[0] if d.get("text_until") else text   # niente prodotti correlati
            m = re.search(d["price_regex"], main) if d.get("price_regex") else None
            if m:
                q.price = parse_eur(m.group(1))
            else:                                                                  # ripiego: JSON-LD / meta tag
                q.price, q.available = generic_price(html)
            if d.get("sold_out_regex") and re.search(d["sold_out_regex"], main):
                q.available = False
            if q.price is None:
                raise ValueError("prezzo non trovato (la pagina e' cambiata?)")
            if d.get("premium_regex") and (m := re.search(d["premium_regex"], text)):
                q.premium_eur = parse_eur(m.group(1))
            if d.get("in_stock_regex") and not re.search(d["in_stock_regex"], main):
                q.available = False
            try:                                                                   # riacquisto pubblicato dal sito
                if d.get("buyback_regex") or d.get("buyback_per_gram_regex"):
                    burl = d.get("buyback_url") or d["url"]
                    btext = text if burl == d["url"] else html_text(page(burl))
                    if d.get("buyback_regex") and (m := re.search(d["buyback_regex"], btext)):
                        q.buyback = parse_eur(m.group(1))
                    elif d.get("buyback_per_gram_regex") and (m := re.search(d["buyback_per_gram_regex"], btext)):
                        q.buyback = parse_eur(m.group(1)) * q.grams
                elif m := re.search(r"Riacquisto\D{0,60}?([\d.]+,\d{2})\s*€", text):
                    q.buyback = parse_eur(m.group(1))
            except Exception:
                pass                         # il prezzo resta valido; il riacquisto passa alla stima
        if q.buyback:
            q.buyback_src = "sito"
        elif d.get("buyback_discount_pct") is not None and spot:
            q.buyback = round(spot * q.grams * (1 - float(d["buyback_discount_pct"]) / 100), 2)
            q.buyback_src = "stima"
        q.shipping = shipping_cost(d, q.price)
        q.sell_cost = float(d.get("sell_cost", 0))
        q.sell_cost_estimated = bool(d.get("sell_cost_estimated", False))
    except Exception as e:  # un sito che non risponde non deve fermare l'agente
        q.error = f"{type(e).__name__}: {e}"[:160]
    return q


def over_spot_pct(total: float, grams: float, spot_g: float) -> float:
    metal = spot_g * grams
    return (total - metal) / metal * 100


# ------------------------------------------------------------------ mercato

def ref_spot():
    """Prezzo di riferimento dell'oro in EUR/g. Ritorna (valore, fonte) oppure (None, '')."""
    try:
        usd_oz = float(http_get("https://api.gold-api.com/price/XAU").json()["price"])
        for url in ("https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR",
                    "https://api.frankfurter.app/latest?from=USD&to=EUR"):
            try:
                fx = float(http_get(url).json()["rates"]["EUR"])
                return usd_oz * fx / OZ, "gold-api.com + cambio BCE"
            except Exception:
                continue
    except Exception:
        pass
    return None, ""


def history():
    """Serie giornaliera [(data, EUR/g)] con fonti di riserva (vedi fetch_prices.gold_daily)."""
    try:
        import fetch_prices
        pts, src, _ = fetch_prices.gold_daily()
        return [(datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"), v / OZ) for t, v in pts][-400:], src
    except Exception:
        return [], ""


def indicators(series, spot):
    """Indicatori semplici sul prezzo in EUR/g. Ritorna None se lo storico e' troppo corto."""
    vals = [v for _, v in series]
    if spot:
        vals.append(spot)
    if len(vals) < 60:
        return None
    last = vals[-1]

    def sma(n):
        return statistics.fmean(vals[-n:]) if len(vals) >= n else None

    win = vals[-252:]
    high = max(win)
    return {
        "last": last, "ma20": sma(20), "ma50": sma(50), "ma200": sma(200),
        "high": high, "low": min(win),
        "vs_ma20": (last / sma(20) - 1) * 100,
        "vs_ma50": (last / sma(50) - 1) * 100,
        "drawdown": (1 - last / high) * 100,
        "percentile": 100 * sum(v <= last for v in win) / len(win),
    }


# ------------------------------------------------------------------ decisione

def decide(best_pct, grams, mk, cfg, today: date):
    """Ritorna (verdetto, motivi). Regole trasparenti: nessuna previsione."""
    s, g = cfg["signal"], str(int(grams))
    limit = s["max_total_over_spot_pct"].get(g, 6.0)
    hard = s.get("hard_max_over_spot_pct", {}).get(g)
    if best_pct is None:
        return "DATI INSUFFICIENTI", ["nessun prezzo valido dai rivenditori"]
    ok, wait = [], []
    (ok if best_pct <= limit else wait).append(
        f"costo totale {num(best_pct, sign=True)}% sull'oro (soglia {num(limit)}%)")
    if mk:
        cap = s.get("max_above_ma20_pct", 1.0)
        (ok if mk["vs_ma20"] <= cap else wait).append(
            f"prezzo {num(mk['vs_ma20'], sign=True)}% rispetto alla media a 20 giorni (max {num(cap, sign=True)}%)")
        need = s.get("min_discount_from_high_pct", 0.0)
        if need > 0:
            (ok if mk["drawdown"] >= need else wait).append(
                f"{mk['drawdown']:.0f}% sotto il massimo a 52 settimane (servono {need:.0f}%)")
    else:
        ok.append("storico prezzi non disponibile: decido solo sui costi")
    if not wait:
        return "COMPRA", ok
    buy_by = cfg["agent"].get("buy_by") or ""
    if buy_by and today.isoformat() >= buy_by and hard is not None and best_pct <= hard:
        return "COMPRA (scadenza)", ["data limite raggiunta, costo sotto il massimo accettabile"] + wait
    return "ASPETTA", wait


# ------------------------------------------------------------------ report

def build_message(verdict, reasons, grams, spot, spot_src, mk, ranked, errors):
    lines = [f"ORO {grams:g} g - {verdict}"]
    if spot:
        l = f"Oro {num(spot)} €/g"
        if mk:
            l += (f" | {mk['drawdown']:.0f}% sotto il max 52 sett. | {num(mk['vs_ma20'], sign=True)}% vs media 20gg"
                  f" | percentile {mk['percentile']:.0f}")
        lines.append(l)
    lines.append("Migliori offerte (prezzo + spedizione):")
    for i, (q, pct) in enumerate(ranked[:3], 1):
        l = f"{i}) {q.dealer} {q.product}: {eur(q.price)} + {eur(q.shipping)} = {eur(q.total)}"
        if pct is not None:
            l += f" ({num(pct, sign=True)}% sull'oro)"
        if not q.shipping_known:
            l += " [spedizione da verificare]"
        if q.loss_pct is not None:
            l += (f" | riacquisto {'~' if q.buyback_src == 'stima' else ''}{eur(q.buyback)}"
                  f"{' meno ' + eur(q.sell_cost) + ' di costi' if q.sell_cost else ''}"
                  f" ({'~' if q.buyback_src == 'stima' else ''}{num(q.loss_pct)}% di perdita immediata)")
        lines.append(l)
    if not ranked:
        lines.append("nessun prezzo valido")
    lines.append("Perché: " + "; ".join(reasons))
    if errors:
        lines.append("Non letti: " + ", ".join(f"{q.dealer} {q.product}" for q in errors))
    lines.append("Non è una previsione né un consiglio finanziario.")
    return "\n".join(lines)


def send(text: str) -> bool:
    """Facoltativo: messaggio Telegram se sono impostati TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID."""
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return False
    requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                  data={"chat_id": chat, "text": text}, timeout=20).raise_for_status()
    return True


# ------------------------------------------------------------------ stato e storico

def read_history():
    p = DATA / "history.csv"
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_history(row: dict):
    DATA.mkdir(exist_ok=True)
    p = DATA / "history.csv"
    new = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HIST_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in HIST_FIELDS})


def read_quotes():
    p = DATA / "quotes.csv"
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_quotes(rows):
    DATA.mkdir(exist_ok=True)
    p = DATA / "quotes.csv"
    if p.exists() and p.read_text(encoding="utf-8").split("\n", 1)[0].strip() != ",".join(QUOTE_FIELDS):
        old = read_quotes()                                  # file di una versione precedente: aggiungo le colonne nuove
        with p.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=QUOTE_FIELDS, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows(old)
    new = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=QUOTE_FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)


def bars_from_rows(rows, per_series=1500):
    """Una serie per rivenditore e taglio: a ogni lettura il prezzo piu' basso tra i prodotti disponibili."""
    best = {}
    for r in rows:
        if r.get("available") == "0" or not r.get("price"):
            continue
        key = (r["dealer"], float(r["grams"]), r["ts_utc"])
        price = float(r["price"])
        if key not in best or price < best[key][0]:
            best[key] = (price, r["product"], float(r["spot_eur_g"]) if r.get("spot_eur_g") else None,
                         float(r["shipping"]) if r.get("shipping") else 0.0,
                         float(r["buyback"]) if r.get("buyback") else None,
                         float(r["sell_cost"]) if r.get("sell_cost") else 0.0,
                         r.get("buyback_src") or ("sito" if r.get("buyback") else ""),
                         0 if r.get("ship_known") == "0" else 1)
    series = {}
    for (dealer, grams, ts), (price, product, spot, ship, bb, sell, src, shk) in sorted(best.items(), key=lambda kv: kv[0][2]):
        t = int(datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        s = series.setdefault((dealer, grams), {"id": f"{dealer.lower().replace(' ', '-')}-{grams:g}", "dealer": dealer,
                                                "grams": grams, "product": product, "points": []})
        s["product"] = product
        s["points"].append([t, round(price, 2), round(spot, 3) if spot else None, round(ship, 2),
                            round(bb, 2) if bb else None, round(sell, 2), src, shk])
    out = list(series.values())
    for s in out:
        s["points"] = s["points"][-per_series:]
    return out


def read_state() -> dict:
    p = DATA / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def write_state(state: dict):
    DATA.mkdir(exist_ok=True)
    (DATA / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def notify_reasons(verdict, best_pct, state, hist, cfg, now: datetime):
    """Quando vale la pena disturbare: nuovo segnale, nuovo minimo di costo, riepilogo del lunedi'."""
    why = []
    if verdict.startswith("COMPRA") and not str(state.get("last_verdict", "")).startswith("COMPRA"):
        why.append("nuovo segnale di acquisto")
    past = [float(r["best_over_pct"]) for r in hist[-90:] if r.get("best_over_pct")]
    if best_pct is not None and len(past) >= 10 and best_pct < min(past) - 0.3:
        why.append("nuovo minimo del costo totale")
    iso = now.isocalendar()
    wk = f"{iso.year}-W{iso.week:02d}"
    if cfg["agent"].get("weekly_digest", True) and now.weekday() == 0 and state.get("last_digest") != wk:
        why.append("riepilogo settimanale")
        state["last_digest"] = wk
    return why


# ------------------------------------------------------------------ pagina di stato

def set_output(name: str, value: str):
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def report_age_minutes(path: Path, now: datetime):
    try:
        gen = json.loads(path.read_text(encoding="utf-8"))["generated"]
        return (now - datetime.strptime(gen, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() / 60
    except Exception:
        return None


def r2(x, n=2):
    return None if x is None else round(x, n)


def page_report(now, grams, spot, spot_src, mk, hist_src, verdict, reasons, ranked, skipped, errors, cfg, hist_rows,
                bars=(), notes=None):
    """Il dizionario che docs/agente.html legge da data/agent.json."""
    g, sig = str(int(grams)), cfg["signal"]

    def qd(q, pct):
        return {"dealer": q.dealer, "product": q.product, "price": r2(q.price), "shipping": r2(q.shipping),
                "shipping_known": q.shipping_known, "total": r2(q.total), "over_pct": r2(pct),
                "buyback": r2(q.buyback), "buyback_src": q.buyback_src, "sell_cost": r2(q.sell_cost),
                "sell_cost_estimated": q.sell_cost_estimated, "net_buyback": r2(q.net_buyback),
                "loss_pct": r2(q.loss_pct), "available": q.available}

    hist = [{"t": r["ts_utc"], "spot": float(r["spot_eur_g"]) if r.get("spot_eur_g") else None,
             "pct": float(r["best_over_pct"]) if r.get("best_over_pct") else None,
             "dealer": r.get("best_dealer", ""), "verdict": r.get("verdict", "")} for r in hist_rows[-500:]]
    return {
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "grams": grams, "verdict": verdict, "reasons": reasons,
        "spot": {"eur_g": r2(spot, 3), "source": spot_src},
        "market": ({k: r2(v, 3) for k, v in mk.items()} | {"source": hist_src}) if mk else None,
        "thresholds": {"max_total_over_spot_pct": sig["max_total_over_spot_pct"].get(g),
                       "max_above_ma20_pct": sig.get("max_above_ma20_pct")},
        "quotes": [qd(q, p) for q, p in ranked] + [qd(q, None) for q in skipped],
        "errors": [{"dealer": q.dealer, "product": q.product, "error": q.error} for q in errors],
        "bars": list(bars), "dealer_notes": notes or {},
        "history": hist,
    }


# ------------------------------------------------------------------ main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--pages", action="store_true", help="scrivi anche il report per la pagina agente.html")
    ap.add_argument("--page-json", default=str(ROOT / "docs" / "data" / "agent.json"))
    ap.add_argument("--force", action="store_true", help="con --pages: rileggi i rivenditori anche se il report e' recente")
    ap.add_argument("--notify", action="store_true", help="facoltativo: messaggio Telegram quando serve")
    ap.add_argument("--no-write", action="store_true", help="non aggiornare data/ ne' la pagina")
    args = ap.parse_args(argv)

    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    grams = float(cfg["agent"].get("target_grams", 10))
    now = datetime.now(timezone.utc)
    page_path = Path(args.page_json)

    if args.pages and not args.force:  # gentilezza verso i siti: non rileggerli a ogni build della pagina
        age, min_age = report_age_minutes(page_path, now), float(cfg["agent"].get("min_age_minutes", 180))
        if age is not None and age < min_age:
            print(f"Report di {age:.0f} minuti fa (minimo {min_age:.0f}): non rileggo i rivenditori.")
            set_output("ran", "false")
            return 0

    spot, spot_src = ref_spot()
    cache = {}                                                                    # una richiesta per pagina, anche se serve a piu' lingotti
    all_quotes = [fetch_quote(d, spot, cache) for d in cfg.get("dealers", []) if d.get("enabled", True)]  # tutti i tagli: servono al grafico
    quotes = [q for q in all_quotes if q.grams == grams]                                   # classifica e verdetto: taglio scelto
    if spot is None:  # ripiego: oro "implicito" nei premi dichiarati dai siti
        imp = [(q.price - q.premium_eur) / q.grams for q in all_quotes if q.price and q.premium_eur]
        if imp:
            spot, spot_src = statistics.median(imp), "implicito dai premi dei rivenditori"

    valid = [q for q in quotes if q.price is not None and q.available]
    skipped = [q for q in quotes if q.price is not None and not q.available]
    ranked = sorted(((q, over_spot_pct(q.total, q.grams, spot) if spot else None) for q in valid),
                    key=lambda t: t[0].total)
    errors = [q for q in all_quotes if q.error]
    best_pct = ranked[0][1] if ranked else None

    series, hist_src = history()
    mk = indicators(series, spot)
    verdict, reasons = decide(best_pct, grams, mk, cfg, now.date())
    msg = build_message(verdict, reasons, grams, spot, spot_src, mk, ranked, errors)
    print(msg)
    for q in errors:
        print(f"  ! {q.dealer} {q.product}: {q.error}", file=sys.stderr)
    print(f"\n(fonti: spot={spot_src or 'n/d'}; storico={hist_src or 'n/d'})")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("```\n" + msg + "\n```\n")

    best = ranked[0][0] if ranked else None
    row = {
        "ts_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "spot_eur_g": f"{spot:.3f}" if spot else "",
        "ma20": f"{mk['ma20']:.3f}" if mk and mk["ma20"] else "",
        "ma50": f"{mk['ma50']:.3f}" if mk and mk["ma50"] else "",
        "ma200": f"{mk['ma200']:.3f}" if mk and mk["ma200"] else "",
        "high252": f"{mk['high']:.3f}" if mk else "",
        "best_dealer": f"{best.dealer} {best.product}" if best else "",
        "best_total_eur": f"{best.total:.2f}" if best else "",
        "best_over_pct": f"{best_pct:.2f}" if best_pct is not None else "",
        "verdict": verdict,
    }
    hist, state = read_history(), read_state()
    if args.notify:  # Telegram facoltativo
        why = notify_reasons(verdict, best_pct, state, hist, cfg, now)
        today = now.date().isoformat()
        if not ranked and state.get("last_error_day") != today:
            send("Agente oro: nessun prezzo letto. I siti potrebbero aver cambiato pagina.\n" + msg)
            state["last_error_day"] = today
        elif why:
            send(f"[{', '.join(why)}]\n{msg}")
    if not args.no_write:
        append_history(row)
        append_quotes([{"ts_utc": row["ts_utc"], "dealer": q.dealer, "product": q.product, "grams": f"{q.grams:g}",
                        "price": f"{q.price:.2f}", "shipping": f"{q.shipping:.2f}",
                        "spot_eur_g": f"{spot:.3f}" if spot else "", "available": "1" if q.available else "0",
                        "buyback": f"{q.buyback:.2f}" if q.buyback else "", "sell_cost": f"{q.sell_cost:.2f}",
                        "buyback_src": q.buyback_src, "ship_known": "1" if q.shipping_known else "0"}
                       for q in all_quotes if q.price is not None])
        state["last_verdict"] = verdict
        write_state(state)
        if args.pages:
            rep = page_report(now, grams, spot, spot_src, mk, hist_src, verdict, reasons, ranked, skipped,
                              errors, cfg, hist + [row], bars_from_rows(read_quotes()),
                              {d["name"]: d["note"] for d in reversed(cfg.get("dealers", [])) if d.get("note")})
            page_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = page_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rep, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, page_path)
    set_output("ran", "true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
