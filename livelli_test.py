# ==========================================
# TEST FILTRO LIVELLI CHIAVE sulla strategia attuale (primo segnale del giorno, SL e TP 2.000$)
# ==========================================
# Regole fissate PRIMA dei dati:
#  - Livelli: PDH e PDL del giorno precedente (candele M5, fuso Roma). Unica definizione.
#  - Filtro (ipotesi del rimbalzo): BUY ammesso solo se 0 <= prezzo - PDL <= 3;
#    SELL ammesso solo se 0 <= PDH - prezzo <= 3. Il prezzo e' quello del segnale.
#  - Base: primo segnale del giorno della strategia attuale, senza filtro. Stessa geometria 2.000$/2.000$.
#    Limite dichiarato: i segnali non sono filtrati dai vincoli sequenziali del live (un trade alla volta).
#  - Scelta sul primo 60% dei giorni, verifica sull'ultimo 40%.
#  - PASSA se in verifica il filtro ha quota SL > 47,6% con p < 0,05 (una coda), n >= 30,
#    e in verifica supera la base.
#  - Metriche secondarie (non nel verdetto): numero di trade e drawdown massimo in dollari.

import math

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from strategies import strategy_hedge
from pattern_trend_m15 import fetch_cached

PAGES = 60
SL_TP = 2000.0
P0 = 0.476
TRAIN_FRAC = 0.6
ALPHA = 0.05
MIN_N = 30
DIST = 3.0


def one_sided_vs(k, n, p0=P0):
    z = (k / n - p0) / math.sqrt(p0 * (1 - p0) / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def wilson(k, n, z=1.96):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def fix_levels():
    """SL e TP fissi a 2.000$ per tutto il test (stessa logica di oos_current)."""
    config.TP_USD = SL_TP
    config.TP_POINTS = SL_TP / config.USD_PER_POINT
    config.SL_USD = SL_TP
    config.SL_POINTS = SL_TP / config.USD_PER_POINT
    config.MIN_SL_USD = SL_TP
    config.MAX_SL_USD = SL_TP


def pdh_pdl(df):
    """PDH e PDL del giorno precedente, indicizzati per data in fuso Roma."""
    rome_date = df.index.tz_localize("UTC").tz_convert(config.TIMEZONE).date
    hi = pd.Series(df["high"].to_numpy()).groupby(rome_date).max()
    lo = pd.Series(df["low"].to_numpy()).groupby(rome_date).min()
    return hi.shift(1), lo.shift(1)


def passes(ts, loser, price, pdh, pdl):
    """Filtro: il segnale BUY (perdente SELL) deve stare sopra il PDL; il SELL sotto il PDH."""
    d = pd.Timestamp(ts).tz_localize("UTC").tz_convert(config.TIMEZONE).date()
    h, l = pdh.get(d), pdl.get(d)
    if h is None or l is None or pd.isna(h) or pd.isna(l):
        return False
    if loser == "SELL":                       # strategia BUY
        return 0 <= price - l <= DIST
    return 0 <= h - price <= DIST             # strategia SELL


def first_trades(ctx, signals, filtered, pdh, pdl):
    """Primo segnale del giorno (che supera il filtro, se attivo) risolto con SL/TP 2.000$."""
    first, taken = {}, set()
    for ts, loser, price in signals:
        i = ctx.pos[ts]
        if not ctx.signal_ok(i):
            continue
        d = int(ctx.day[i])
        if d in taken:
            continue
        if filtered and not passes(ts, loser, price, pdh, pdl):
            continue
        taken.add(d)
        t = bh.run_trade(ctx, i, loser, price, SL_TP, config.SLIPPAGE_MAX_USD)
        if t is not None and t["result"] in ("SL", "TP"):
            first[d] = t
    return first


def summarize(name, first):
    rows = sorted((pd.Timestamp(str(d)), t["result"] == "SL", t["pnl"]) for d, t in first.items())
    tr = pd.DataFrame(rows, columns=["date", "sl", "pnl"])
    if tr.empty:
        return f"{name}: nessun trade risolto.", None
    cum = tr["pnl"].cumsum()
    dd = float((cum - cum.cummax()).min())
    cut = int(len(tr) * TRAIN_FRAC)
    out = [f"{name}: trade {len(tr)} | SL prima del TP {tr['sl'].mean():.1%} | drawdown massimo {dd:,.0f} $"]
    res = {}
    for label, part in (("SCELTA", tr.iloc[:cut]), ("VERIFICA", tr.iloc[cut:])):
        n = len(part)
        if n < MIN_N:
            out.append(f"  {label}: campioni insufficienti (n={n})")
            continue
        k = int(part["sl"].sum())
        lo, hi = wilson(k, n)
        p = one_sided_vs(k, n)
        out.append(f"  {label}: SL {k / n:.1%} (n={n}, IC95 {lo:.1%}-{hi:.1%}) | p vs 47,6% = {p:.4f}")
        res[label] = (k / n, p)
    return "\n".join(out), res


def main():
    fix_levels()
    df = fetch_cached(PAGES)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    ctx = bh.Ctx(df)
    signals = sorted(strategy_hedge.run(df), key=lambda s: s[0])
    pdh, pdl = pdh_pdl(df)
    txt_base, _ = summarize("BASE", first_trades(ctx, signals, False, pdh, pdl))
    txt_filt, res = summarize("FILTRO LIVELLI", first_trades(ctx, signals, True, pdh, pdl))
    print(txt_base)
    print(txt_filt)
    ok = False
    if "VERIFICA" in res and "SCELTA" in res:
        ok = res["VERIFICA"][0] > P0 and res["VERIFICA"][1] < ALPHA
    print(f"VERDETTO: {'PASSA' if ok else 'NON PASSA'}")


if __name__ == "__main__":
    main()
