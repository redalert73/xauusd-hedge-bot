# ==========================================
# TEST FUORI CAMPIONE: la strategia attuale con SL 2.000$ e TP 2.000$ sul PRIMO segnale di ogni giorno
# ==========================================
# Ipotesi fissata prima dei dati: la quota di SL prima del TP, sul primo trade del giorno con SL e TP
# a 2.000$, e' > 50% in modo stabile. Il primo trade del giorno non dipende dagli esiti precedenti.
# Scelta sul primo 60% dei giorni, verifica sull'ultimo 40%.
# PASSA se in verifica la quota di SL e' > 47,6% con p < 0,05 (una coda, vs 47,6%) e lo stesso sopra 47,6% nella scelta.

import math

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from regime_intraday import fetch_history

PAGES = 60
SL_TP = 2000.0
TRAIN_FRAC = 0.6
ALPHA = 0.05
P0 = 0.476               # soglia del vantaggio con geometria 2.000/2.000 (stessa degli altri test)
MIN_N = 30


def wilson(k, n, z=1.96):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def one_sided_vs_half(k, n):
    z = (k / n - P0) / math.sqrt(P0 * (1 - P0) / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def fix_levels():
    """SL e TP fissi a 2.000$ per tutto il test (il primo trade del giorno ha SL = 2.000$ anche con la config attuale)."""
    config.TP_USD = SL_TP
    config.TP_POINTS = SL_TP / config.USD_PER_POINT
    config.SL_USD = SL_TP
    config.SL_POINTS = SL_TP / config.USD_PER_POINT
    config.MIN_SL_USD = SL_TP
    config.MAX_SL_USD = SL_TP


def analyze(df):
    fix_levels()
    ctx = bh.Ctx(df)
    trades = bh.sequential_trades(ctx, df)
    first = {}
    for t in sorted(trades, key=lambda x: x["i"]):
        if t["result"] not in ("SL", "TP"):
            continue
        d = int(ctx.day[t["i"]])
        if d not in first:
            first[d] = t
    if not first:
        return "Nessun trade risolto."
    rows = sorted((pd.Timestamp(str(d)), t["result"] == "SL") for d, t in first.items())
    tr = pd.DataFrame(rows, columns=["date", "sl"])
    cut = int(len(tr) * TRAIN_FRAC)
    out = [f"Giorni con primo trade risolto: {len(tr)} | SL prima del TP (tutto il periodo): {tr['sl'].mean():.1%}"]
    verdict = {}
    for name, part in (("SCELTA", tr.iloc[:cut]), ("VERIFICA", tr.iloc[cut:])):
        n = len(part)
        if n < MIN_N:
            out.append(f"{name}: campioni insufficienti (n={n})")
            continue
        k = int(part["sl"].sum())
        lo, hi = wilson(k, n)
        p = one_sided_vs_half(k, n)
        out.append(f"{name}: SL {k / n:.1%} (n={n}, IC95 {lo:.1%}-{hi:.1%}) | p (una coda, vs 50%) = {p:.4f}")
        verdict[name] = (k / n, p)
    ok = ("VERIFICA" in verdict and verdict["VERIFICA"][0] > P0 and verdict["VERIFICA"][1] < ALPHA
          and "SCELTA" in verdict and verdict["SCELTA"][0] > P0)
    out.append(f"VERDETTO: {'PASSA' if ok else 'NON PASSA'}")
    return "\n".join(out)


def main():
    df = fetch_history(PAGES)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(analyze(df))


if __name__ == "__main__":
    main()
