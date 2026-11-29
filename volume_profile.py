# ==========================================
# TEST VOLUME PROFILE (un'ipotesi, dati M5)
# ==========================================
# Ipotesi fissata prima dei dati: il Value Area High/Low (70% del volume) del giorno precedente
# e' un livello di ritorno. Primo tocco del giorno (in finestra segnali):
#   tocco del VAH -> perdente BUY (il prezzo torna in giu', lo SL del BUY si tocca);
#   tocco del VAL -> perdente SELL.
# Parametri fissi: bin da 0,5$, value area 70%. Trade con le regole del live (SL/TP da config).
# Scelta: primo 60% dei trade; verifica: ultimo 40%. PASSA se la quota di SL in verifica e' > 50%
# con p < 0,05 (una coda) e lo stesso sopra 50% nella scelta.

import math
import sys

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from regime_intraday import fetch_history

PAGES = 60
BIN = 0.5
VA_SHARE = 0.70
TRAIN_FRAC = 0.6
ALPHA = 0.05
MIN_N = 30


def value_area(day):
    """VAL e VAH del giorno: bin di prezzo tipico con volume, espansione attorno al POC fino al 70%."""
    tp = ((day["high"] + day["low"] + day["close"]) / 3).to_numpy()
    vol = day["volume"].to_numpy()
    if vol.sum() <= 0:
        return None
    bins = np.floor(tp / BIN).astype(int)
    prof = pd.Series(vol, index=bins).groupby(level=0).sum().sort_index()
    total = prof.sum()
    poc = int(np.argmax(prof.to_numpy()))
    lo = hi = poc
    acc = prof.iloc[poc]
    while acc < VA_SHARE * total:
        up = prof.iloc[hi + 1] if hi + 1 < len(prof) else -1
        down = prof.iloc[lo - 1] if lo - 1 >= 0 else -1
        if up < 0 and down < 0:
            break
        if up >= down:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += down
    return prof.index[lo] * BIN, (prof.index[hi] + 1) * BIN


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def one_sided_vs_half(k, n):
    p = k / n
    z = (p - 0.5) / math.sqrt(0.25 / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def analyze(df):
    out = []
    if "volume" not in df.columns:
        return "Volume assente nei dati: test impossibile."
    nz = (df["volume"] > 0).mean()
    out.append(f"Controllo volume: candele con volume > 0 {nz:.1%} | volume medio {df['volume'].mean():.1f}")
    if nz < 0.9:
        out.append("Volume non affidabile (troppe candele a zero): test non eseguito.")
        return "\n".join(out)

    ctx = bh.Ctx(df)
    rome = df.index.tz_localize("UTC").tz_convert(config.TIMEZONE)
    days = pd.Series(rome.date, index=df.index)
    day_levels = {}
    for d, part in df.groupby(days):
        v = value_area(part)
        if v:
            day_levels[d] = v
    dates = sorted(day_levels)
    prev_of = {d: dates[k - 1] for k, d in enumerate(dates) if k > 0}

    rows = []
    touched = set()
    for i in range(ctx.n):
        d = days.iloc[i]
        if d not in prev_of or d in touched or not ctx.signal_ok(i):
            continue
        val, vah = day_levels[prev_of[d]]
        h, l = df["high"].iloc[i], df["low"].iloc[i]
        if h >= vah:
            loser = "BUY"
        elif l <= val:
            loser = "SELL"
        else:
            continue
        touched.add(d)
        t = bh.run_trade(ctx, i, loser, ctx.c[i], config.SL_USD, config.SLIPPAGE_MAX_USD)
        if t is None or t["result"] not in ("SL", "TP"):
            continue
        flip = "SELL" if loser == "BUY" else "BUY"
        tf = bh.run_trade(ctx, i, flip, ctx.c[i], config.SL_USD, config.SLIPPAGE_MAX_USD)
        rows.append((pd.Timestamp(d), t["result"] == "SL", tf is not None and tf["result"] == "SL"))

    if not rows:
        out.append("Nessun evento risolto.")
        return "\n".join(out)
    tr = pd.DataFrame(rows, columns=["date", "sl", "sl_opposite"]).sort_values("date")
    cut = int(len(tr) * TRAIN_FRAC)
    out.append(f"Eventi risolti: {len(tr)} | quota SL prima del TP: {tr['sl'].mean():.1%} | "
               f"con direzione opposta (confronto): {tr['sl_opposite'].mean():.1%}")
    verdict = {}
    for name, part in (("SCELTA", tr.iloc[:cut]), ("VERIFICA", tr.iloc[cut:])):
        n = len(part)
        if n < MIN_N:
            out.append(f"{name}: campioni insufficienti (n={n})")
            continue
        k = int(part["sl"].sum())
        lo_ci, hi_ci = wilson(k, n)
        p = one_sided_vs_half(k, n)
        out.append(f"{name}: SL {k / n:.1%} (n={n}, IC95 {lo_ci:.1%}-{hi_ci:.1%}) | p (una coda, vs 50%) = {p:.4f}")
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
