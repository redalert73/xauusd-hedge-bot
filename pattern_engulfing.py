# ==========================================
# TEST PATTERN: engulfing vicino alla EMA20 nel regime di trend (un'ipotesi, dati M5)
# ==========================================
# Ipotesi fissata prima dei dati:
#   Engulfing rialzista (corpo che avvolge la candela rossa precedente), chiusura sopra EMA20,
#   EMA9 > EMA20 > EMA200, corpo >= 0,5 ATR14  -> perdente SELL (il prezzo continua su).
#   Engulfing ribassista, chiusura sotto EMA20, EMA9 < EMA20 < EMA200 -> perdente BUY.
# Un solo evento al giorno (il primo). Entrata a chiusura della candela. SL 2.000$, TP 2.000$.
# Scelta sul primo 60% dei trade, verifica sull'ultimo 40%.
# PASSA se in verifica la quota di SL e' > 50% con p < 0,05 (una coda) e lo stesso sopra 50% nella scelta.

import math
import sys

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from regime_intraday import fetch_history

PAGES = 60
SL_USD = 2000.0
TP_USD = 2000.0
TRAIN_FRAC = 0.6
ALPHA = 0.05
MIN_N = 30


def one_sided_vs_half(k, n):
    z = (k / n - 0.5) / math.sqrt(0.25 / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def wilson(k, n, z=1.96):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def events(df):
    """Restituisce una lista di (indice, perdente) con il primo engulfing del giorno."""
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    ema9 = c.ewm(span=9, adjust=False).mean()
    ema20 = c.ewm(span=20, adjust=False).mean()
    ema200 = c.ewm(span=200, adjust=False).mean()
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    body = (c - o).abs()
    bull_eng = (c.shift() < o.shift()) & (c > o) & (o <= c.shift()) & (c >= o.shift())
    bear_eng = (c.shift() > o.shift()) & (c < o) & (o >= c.shift()) & (c <= o.shift())
    up = (ema9 > ema20) & (ema20 > ema200) & (c > ema20) & bull_eng & (body >= 0.5 * atr)
    dn = (ema9 < ema20) & (ema20 < ema200) & (c < ema20) & bear_eng & (body >= 0.5 * atr)
    return up.to_numpy(), dn.to_numpy()


def analyze(df):
    config.TP_USD = TP_USD
    config.TP_POINTS = TP_USD / config.USD_PER_POINT   # il TP dei trade simulati deve essere quello del test
    ctx = bh.Ctx(df)
    up, dn = events(df)
    rome_day = df.index.tz_localize("UTC").tz_convert(config.TIMEZONE).date
    rows, seen = [], set()
    for i in range(ctx.n):
        if not (up[i] or dn[i]) or not ctx.signal_ok(i):
            continue
        d = rome_day[i]
        if d in seen:
            continue
        loser = "SELL" if up[i] else "BUY"
        t = bh.run_trade(ctx, i, loser, ctx.c[i], SL_USD, config.SLIPPAGE_MAX_USD)
        if t is None or t["result"] not in ("SL", "TP"):
            continue
        seen.add(d)
        flip = "BUY" if loser == "SELL" else "SELL"
        tf = bh.run_trade(ctx, i, flip, ctx.c[i], SL_USD, config.SLIPPAGE_MAX_USD)
        rows.append((pd.Timestamp(d), t["result"] == "SL", tf is not None and tf["result"] == "SL"))
    if not rows:
        return "Nessun evento risolto."
    tr = pd.DataFrame(rows, columns=["date", "sl", "sl_opposite"]).sort_values("date")
    cut = int(len(tr) * TRAIN_FRAC)
    out = [f"Eventi risolti: {len(tr)} | SL prima del TP: {tr['sl'].mean():.1%} | "
           f"direzione opposta (confronto): {tr['sl_opposite'].mean():.1%}"]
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
    ok = ("VERIFICA" in verdict and verdict["VERIFICA"][0] > 0.5 and verdict["VERIFICA"][1] < ALPHA
          and "SCELTA" in verdict and verdict["SCELTA"][0] > 0.5)
    out.append(f"VERDETTO: {'PASSA' if ok else 'NON PASSA'}")
    return "\n".join(out)


def main():
    df = fetch_history(PAGES)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(analyze(df))


if __name__ == "__main__":
    main()
