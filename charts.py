"""
charts.py - grafici SVG senza dipendenze, da incorporare in ORO.md (GitHub li mostra anche da telefono).

Due grafici, in euro al grammo cosi' oro e lingotti da 10 g e 20 g stanno sulla stessa scala:
  - ultime 2 settimane: oro (storico e spot letti dall'agente) e prezzi dei rivenditori;
  - ultimi 5 anni: oro e i prezzi dei rivenditori dal primo giorno registrato.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from xml.sax.saxutils import escape

DAY = 86400
OZ = 31.1034768
GOLD = "#b8860b"
DEALER = {"Orovilla": "#c2410c", "Italpreziosi": "#2563eb", "StoneX": "#15803d"}
EXTRA = ["#9333ea", "#0e7490", "#be185d"]
FONT = "system-ui,-apple-system,'Segoe UI',Roboto,sans-serif"


def nice_ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1
    span = hi - lo
    step = 10 ** math.floor(math.log10(span / n))
    for m in (1, 2, 2.5, 5, 10):
        if span / (step * m) <= n:
            step *= m
            break
    v, out = math.floor(lo / step) * step, []
    while v <= hi + step * 1e-6:
        out.append(round(v, 8))
        v += step
    return out


def ts_of(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def chart_svg(title, series, x0, x1, xticks, note="", width=720):
    """series: [{name, color, points:[(ts, valore)], dash:bool, dots:bool}]; xticks: [(ts, etichetta)]."""
    # legenda su piu' righe se serve
    items, x, row = [], 12, 0
    for s in series:
        w = 26 + 6.6 * len(s["name"])
        if x + w > width - 8 and x > 12:
            x, row = 12, row + 1
        items.append((x, row, s))
        x += w + 8
    T, B, L, R = 44 + 17 * (row + 1), 44, 64, 18
    height = 330 + 17 * (row + 1)
    vals = [v for s in series for _, v in s["points"]]
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-label="{escape(title)}" font-family="{FONT}">'
            f'<title>{escape(title)}</title><rect width="{width}" height="{height}" rx="10" fill="#ffffff" stroke="#d9d4c7"/>'
            f'<text x="12" y="24" font-size="15" font-weight="700" fill="#1d1b16">{escape(title)}</text>')
    if not vals:
        return (head + f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" font-size="14" fill="#6b665a">'
                f'Dati non disponibili</text><text x="{width / 2}" y="{height / 2 + 20}" text-anchor="middle" '
                f'font-size="11" fill="#6b665a">{escape(note)}</text></svg>')
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1.0
    yt = nice_ticks(lo - pad, hi + pad)
    lo, hi = min(lo - pad, yt[0]), max(hi + pad, yt[-1])
    px = lambda t: L + (t - x0) / ((x1 - x0) or 1) * (width - L - R)
    py = lambda v: T + (hi - v) / (hi - lo) * (height - T - B)
    out = [head]
    for it in items:                                                      # legenda
        x, r, s = it
        y = 40 + 17 * r
        dash = ' stroke-dasharray="5 3"' if s.get("dash") else ""
        out.append(f'<line x1="{x}" x2="{x + 18}" y1="{y - 4}" y2="{y - 4}" stroke="{s["color"]}" stroke-width="3"{dash}/>'
                   f'<text x="{x + 22}" y="{y}" font-size="11.5" fill="#333">{escape(s["name"])}</text>')
    for v in yt:                                                          # griglia e asse y
        y = py(v)
        out.append(f'<line x1="{L}" x2="{width - R}" y1="{y:.1f}" y2="{y:.1f}" stroke="#ece8dd"/>'
                   f'<text x="{L - 6}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#6b665a">'
                   f'{v:,.0f} €/g</text>'.replace(",", "."))
    for t, label in xticks:                                               # asse x
        if x0 <= t <= x1:
            x = px(t)
            out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T}" y2="{height - B}" stroke="#f3f0e8"/>'
                       f'<text x="{x:.1f}" y="{height - B + 16}" text-anchor="middle" font-size="11" fill="#6b665a">'
                       f'{escape(label)}</text>')
    for s in series:                                                      # linee e punti
        pts = [(px(t), py(v)) for t, v in sorted(s["points"]) if x0 <= t <= x1]
        if len(pts) >= 2:
            dash = ' stroke-dasharray="5 3"' if s.get("dash") else ""
            out.append('<polyline fill="none" stroke="%s" stroke-width="2" stroke-linejoin="round"%s points="%s"/>'
                       % (s["color"], dash, " ".join(f"{a:.1f},{b:.1f}" for a, b in pts)))
        if s.get("dots") or len(pts) == 1 or (0 < len(pts) <= 40 and s.get("markers")):
            out += [f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3.2" fill="{s["color"]}" stroke="#fff" stroke-width="1"/>' for a, b in pts]
    if note:
        out.append(f'<text x="12" y="{height - 10}" font-size="10.5" fill="#6b665a">{escape(note)}</text>')
    return "".join(out) + "</svg>"


def gold_points(prices):
    """[(timestamp, EUR/g)] dal fixing LBMA, se disponibile."""
    lb = next((s for s in (prices or {}).get("series", []) if s.get("kind") == "lbma"), None)
    return [(t, v / OZ) for t, v in (lb or {}).get("y10", [])]


def gold_name(prices):
    """Nome dell'oro secondo la fonte realmente usata (il fixing LBMA puo' rispondere 403)."""
    lb = next((s for s in (prices or {}).get("series", []) if s.get("kind") == "lbma"), None)
    return {"LBMA": "Oro (fixing LBMA)", "DBnomics": "Oro (fixing LBMA)", "Yahoo oro/cambio": "Oro (future in euro)",
            "Stooq": "Oro (spot in euro)"}.get((lb or {}).get("source"), "Oro")


def dealer_series(agent, start, end):
    out, extra = [], 0
    for b in sorted((agent or {}).get("bars", []), key=lambda b: (b["dealer"], b["grams"])):
        pts = [(t, price / b["grams"]) for t, price, _ in b["points"] if start <= t <= end]
        if not pts:
            continue
        color = DEALER.get(b["dealer"])
        if not color:
            color, extra = EXTRA[extra % len(EXTRA)], extra + 1
        out.append({"name": f"{b['dealer']} {b['grams']:g} g", "color": color, "points": pts,
                    "dash": b["grams"] >= 20, "markers": True})
    return out


def two_weeks_chart(prices, agent, now_ts):
    start = now_ts - 14 * DAY
    gold = [(t + 15 * 3600, v) for t, v in gold_points(prices) if start <= t + 15 * 3600 <= now_ts]   # chiusura ~15:00 UTC
    for h in (agent or {}).get("history", []):
        if h.get("spot"):
            t = ts_of(h["t"])
            if start <= t <= now_ts:
                gold.append((t, h["spot"]))
    series = [{"name": gold_name(prices) + " e spot", "color": GOLD, "points": sorted(gold), "markers": True}]
    series += dealer_series(agent, start, now_ts)
    d0 = (start // DAY + 1) * DAY
    ticks = [(d0 + i * DAY, datetime.fromtimestamp(d0 + i * DAY, timezone.utc).strftime("%d/%m")) for i in range(0, 14, 2)]
    note = "Euro al grammo; i lingotti includono il premio del rivenditore (spedizione esclusa)."
    return chart_svg("Ultime 2 settimane: oro e lingotti", series, start, now_ts, ticks, note)


def five_year_chart(prices, agent, now_ts):
    start = now_ts - 1826 * DAY
    gold = [(t, v) for t, v in gold_points(prices) if start <= t <= now_ts]
    series = [{"name": gold_name(prices), "color": GOLD, "points": gold}]
    dealers = dealer_series(agent, start, now_ts)
    for d in dealers:
        d["dots"], d["dash"] = True, False
    series += dealers
    y0 = datetime.fromtimestamp(start, timezone.utc).year + 1
    ticks = [(int(datetime(y, 1, 1, tzinfo=timezone.utc).timestamp()), str(y))
             for y in range(y0, datetime.fromtimestamp(now_ts, timezone.utc).year + 1)]
    first = min((p[0] for d in dealers for p in d["points"]), default=None)
    note = ("Prezzi dei rivenditori dal " + datetime.fromtimestamp(first, timezone.utc).strftime("%d/%m/%Y")
            + ": prima non sono recuperabili." if first else
            "Storico dell'oro non disponibile: vedi la diagnostica in ORO.md." if not gold else
            "Nessun prezzo dei rivenditori registrato.")
    return chart_svg("Ultimi 5 anni: oro e lingotti", series, start, now_ts, ticks, note)
