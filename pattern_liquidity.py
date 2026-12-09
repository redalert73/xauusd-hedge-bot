# ==========================================
# TEST STRATEGIA LIQUIDITA' (video "pattern di mercato basato sulla lettura della liquidita'")
# ==========================================
# Regole fissate PRIMA dei dati:
#  - Swing M15: massimo (minimo) piu' alto (basso) delle 2 candele vicine. Confermato 2 candele dopo.
#  - Sweep ribassista (atteso SHORT): su una candela M15 il massimo supera l'ultimo swing high
#    confermato e la chiusura torna sotto di esso. Speculare per lo sweep rialzista (atteso LONG).
#  - Finestra: 20 candele M15 dopo lo sweep. Se il prezzo supera il massimo dello sweep (LONG: minimo) il setup si annulla.
#  - Zona di ritracciamento: tra L + f_lo*(H-L) e L + f_hi*(H-L), dove H = estremo dello sweep e L = estremo
#    opposto raggiunto dopo lo sweep (fino alla candela precedente). Varianti dichiarate: (0,50-0,79) e (0,38-0,62).
#  - Trigger M5: candela che tocca la zona, chiude dentro la zona, nella direzione attesa,
#    con corpo >= 0,5 ATR(14) M5.  Entrata al close di quella candela.
#  - Ipotesi: H1 il perdente va nella direzione della strategia; H2 il perdente va nella direzione opposta.
#    Geometria fissa del progetto: SL 2.000$ e TP 2.000$ misurati dall'ingresso.
#  - Un evento al giorno (il primo). Scelta sul primo 60% dei trade, verifica sull'ultimo 40%.
# PASSA se, per una ipotesi, la variante scelta nella SCELTA ha SL > 47,6% e in VERIFICA
#   SL > 47,6% con p < 0,025 (una coda, due ipotesi) e n >= 30.

import math

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from regime_intraday import fetch_history

PAGES = 60
SL_USD = 2000.0
TP_USD = 2000.0
P0 = 0.476               # soglia: quota di SL che rende il vantaggio della geometria 2.000/2.000 (vedi report)
TRAIN_FRAC = 0.6
ALPHA = 0.025            # 0,05 diviso due ipotesi
MIN_N = 30
WINDOW_M15 = 20
VARIANTS = {"zona 50-79": (0.50, 0.79), "zona 38-62": (0.38, 0.62)}


def one_sided_vs(k, n, p0=P0):
    z = (k / n - p0) / math.sqrt(p0 * (1 - p0) / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def wilson(k, n, z=1.96):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def m15_swings(m15):
    """Per ogni candela M15 j: ultimo swing high e low CONFERMATI entro la candela j (nessun lookahead)."""
    h, l = m15["high"].to_numpy(), m15["low"].to_numpy()
    n = len(h)
    last_sh = np.full(n, np.nan)
    last_sl = np.full(n, np.nan)
    cur_sh = cur_sl = np.nan
    for j in range(4, n):
        k = j - 2                      # candela candidata: confermata da j (2 candele dopo)
        if h[k] > max(h[k - 2], h[k - 1], h[k + 1], h[k + 2]):
            cur_sh = h[k]
        if l[k] < min(l[k - 2], l[k - 1], l[k + 1], l[k + 2]):
            cur_sl = l[k]
        last_sh[j] = cur_sh
        last_sl[j] = cur_sl
    return last_sh, last_sl


def sweeps(m15):
    """Lista di setup: (inizio M15, direzione 'SHORT'/'LONG', estremo dello sweep H o L)."""
    h, l, c = m15["high"].to_numpy(), m15["low"].to_numpy(), m15["close"].to_numpy()
    last_sh, last_sl = m15_swings(m15)
    out = []
    for j in range(5, len(h)):
        prev_sh, prev_sl = last_sh[j - 1], last_sl[j - 1]
        if not np.isnan(prev_sh) and h[j] > prev_sh and c[j] < prev_sh:
            out.append((m15.index[j], "SHORT", h[j]))
        elif not np.isnan(prev_sl) and l[j] < prev_sl and c[j] > prev_sl:
            out.append((m15.index[j], "LONG", l[j]))
    return out


def find_entry(hh, ll, oo, cc, atr, i0, i1, ext, f_lo, f_hi):
    """Cerca l'entrata su M5 tra gli indici i0 e i1 (esclusi), per uno SHORT.
    Per un LONG chiamare con i prezzi invertiti (hh=-low, ll=-high, oo=-open, cc=-close)."""
    extreme = np.inf                       # minimo raggiunto dopo lo sweep
    for i in range(i0, i1):
        if hh[i] > ext:                    # il massimo dello sweep e' stato superato: setup annullato
            return None
        if np.isfinite(extreme):
            leg = ext - extreme
            if leg > 0:
                zlo = extreme + f_lo * leg
                zhi = extreme + f_hi * leg
                body = oo[i] - cc[i]
                if (ll[i] <= zhi and hh[i] >= zlo and zlo <= cc[i] <= zhi
                        and body > 0 and body >= 0.5 * atr[i]):
                    return i
        extreme = min(extreme, ll[i])
    return None


def analyze(df):
    config.TP_USD = TP_USD
    config.TP_POINTS = TP_USD / config.USD_PER_POINT
    ctx = bh.Ctx(df)
    o, h, l, c = df["open"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - df["close"].shift()).abs(),
                    (df["low"] - df["close"].shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean().to_numpy()
    m15 = df.resample("15min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    setups = sweeps(m15)
    idx = df.index.values
    rome_day = df.index.tz_localize("UTC").tz_convert(config.TIMEZONE).date
    inv = (-l, -h, -o, -c)                 # prezzi invertiti per i setup LONG

    results = {}                           # variante -> lista di (data, esito H1, esito H2)
    for name, (f_lo, f_hi) in VARIANTS.items():
        rows, seen = [], set()
        for t0, dirn, ext in setups:
            i0 = int(np.searchsorted(idx, np.datetime64(t0 + pd.Timedelta(minutes=15))))
            i1 = int(np.searchsorted(idx, np.datetime64(t0 + pd.Timedelta(minutes=15 * (WINDOW_M15 + 1)))))
            if dirn == "SHORT":
                i = find_entry(h, l, o, c, atr, i0, i1, ext, f_lo, f_hi)
                strat_loser = "SELL"
            else:
                hh, ll, oo, cc = inv
                i = find_entry(hh, ll, oo, cc, atr, i0, i1, -ext, f_lo, f_hi)
                strat_loser = "BUY"
            if i is None or not ctx.signal_ok(i):
                continue
            d = rome_day[i]
            if d in seen:
                continue
            opp = "BUY" if strat_loser == "SELL" else "SELL"
            t1 = bh.run_trade(ctx, i, strat_loser, ctx.c[i], SL_USD, config.SLIPPAGE_MAX_USD)
            t2 = bh.run_trade(ctx, i, opp, ctx.c[i], SL_USD, config.SLIPPAGE_MAX_USD)
            if t1 is None or t1["result"] not in ("SL", "TP") or t2 is None or t2["result"] not in ("SL", "TP"):
                continue
            seen.add(d)
            rows.append((pd.Timestamp(d), t1["result"] == "SL", t2["result"] == "SL"))
        results[name] = pd.DataFrame(rows, columns=["date", "H1", "H2"]).sort_values("date")

    out = []
    for name, tr_df in results.items():
        if tr_df.empty:
            out.append(f"{name}: nessun evento risolto.")
            continue
        out.append(f"{name}: eventi {len(tr_df)} | SL prima del TP H1 {tr_df['H1'].mean():.1%} | H2 {tr_df['H2'].mean():.1%}")
    verdict_ok = False
    for hyp in ("H1", "H2"):
        best = None
        for name, tr_df in results.items():
            cut = int(len(tr_df) * TRAIN_FRAC)
            train, test = tr_df.iloc[:cut], tr_df.iloc[cut:]
            if len(train) < MIN_N:
                continue
            rate = train[hyp].mean()
            if best is None or rate > best[1]:
                best = (name, rate)
        if best is None:
            out.append(f"{hyp}: campioni insufficienti nella SCELTA")
            continue
        name = best[0]
        tr_df = results[name]
        cut = int(len(tr_df) * TRAIN_FRAC)
        for label, part in (("SCELTA", tr_df.iloc[:cut]), ("VERIFICA", tr_df.iloc[cut:])):
            n = len(part)
            if n < MIN_N:
                out.append(f"{hyp} {label} ({name}): campioni insufficienti (n={n})")
                continue
            k = int(part[hyp].sum())
            lo, hi = wilson(k, n)
            p = one_sided_vs(k, n)
            out.append(f"{hyp} {label} ({name}): SL {k / n:.1%} (n={n}, IC95 {lo:.1%}-{hi:.1%}) | p vs 47,6% = {p:.4f}")
            if label == "VERIFICA" and k / n > P0 and p < ALPHA:
                verdict_ok = True
    out.append(f"VERDETTO: {'PASSA' if verdict_ok else 'NON PASSA'}")
    return "\n".join(out)


def main():
    df = fetch_history(PAGES)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(analyze(df))


if __name__ == "__main__":
    main()
