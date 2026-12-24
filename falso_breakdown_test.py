# ==========================================
# TEST STRATEGIA FALSO BREAKDOWN M15 (dal video): SL e TP fissi 2.000$, un trade al giorno
# ==========================================
# Regole fissate PRIMA dei dati:
#  - ATR14 su candele M15 chiuse.
#  - Range: ultime 16 candele M15 prima del trigger, con massimo-minimo <= 2 ATR.
#  - Impulso: nelle 8 candele M15 prima del range, un movimento massimo-minimo >= 1,5 ATR.
#  - Validita': almeno 3 candele che toccano il lato alto (high >= RH - 0,2 ATR) e
#    almeno 3 che toccano il lato basso (low <= RL + 0,2 ATR).
#  - Trigger (solo long): candela M15 che rompe sotto RL (low < RL) e chiude dentro (close >= RL).
#  - Ingresso: limit a RL, valido per le 12 candele M5 dopo la chiusura del trigger. Se non riempito, nessun trade.
#  - SL 2.000$ e TP 2.000$ fissi (geometria del bot). Un trade al giorno: il primo riempito.
#  - Verdetto: come livelli_test (verifica sopra 47,6%, p < 0,05, n >= 30).
#  - Informativo, non nel verdetto: stessa operazione con filtro H4 (EMA50 H4 in salita e close sopra).
# Limiti: ingresso e TP/SL valutati dalla candela successiva al riempimento (come negli altri test);
#  l'impulso e' misurato come escursione massimo-minimo, non come corsa direzionale.

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from pattern_trend_m15 import fetch_cached
from livelli_test import PAGES, SL_TP, fix_levels, summarize, P0, ALPHA, MIN_N

ATR_N = 14
IMPULSE_ATR = 1.5
IMPULSE_CANDLES = 8
RANGE_CANDLES = 16
RANGE_MAX_ATR = 2.0
TOUCHES_MIN = 3
TOUCH_ATR = 0.2
FILL_CANDLES = 12


def resample(df, rule):
    return df.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()


def atr(m):
    pc = m["close"].shift(1)
    tr = pd.concat([m["high"] - m["low"], (m["high"] - pc).abs(), (m["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(ATR_N).mean()


def setup_at(k, H, L, C, A):
    """Restituisce RL se la candela k e' un falso breakdown valido, altrimenti None."""
    a = A[k - 1]
    if not np.isfinite(a) or a <= 0:
        return None
    w = slice(k - RANGE_CANDLES, k)                              # range: 16 candele prima del trigger
    imp = slice(k - RANGE_CANDLES - IMPULSE_CANDLES, k - RANGE_CANDLES)
    if k - RANGE_CANDLES - IMPULSE_CANDLES < 0:
        return None
    RH, RL = H[w].max(), L[w].min()
    if RH - RL > RANGE_MAX_ATR * a:
        return None
    if H[imp].max() - L[imp].min() < IMPULSE_ATR * a:
        return None
    if np.sum(H[w] >= RH - TOUCH_ATR * a) < TOUCHES_MIN or np.sum(L[w] <= RL + TOUCH_ATR * a) < TOUCHES_MIN:
        return None
    if L[k] < RL and C[k] >= RL:                                 # rottura sotto e rientro
        return RL
    return None


def h4_bull(t, m4, e4):
    """Filtro informativo: ultima candela H4 chiusa con close sopra EMA50 e EMA50 in salita."""
    pos = np.searchsorted(m4.index.values, np.datetime64(t - pd.Timedelta(hours=4)), side="right") - 1
    if pos < 3:
        return False
    return m4["close"].iloc[pos] > e4[pos] and e4[pos] > e4[pos - 3]


def trades(ctx, df, m15, A, m4, e4, use_h4):
    idx5 = df.index.values
    l5 = df["low"].to_numpy()
    H, L, C = m15["high"].to_numpy(), m15["low"].to_numpy(), m15["close"].to_numpy()
    t15 = m15.index
    first = {}
    for k in range(RANGE_CANDLES + IMPULSE_CANDLES + ATR_N + 1, len(m15)):
        RL = setup_at(k, H, L, C, A)
        if RL is None:
            continue
        if use_h4 and not h4_bull(t15[k], m4, e4):
            continue
        close15 = t15[k] + pd.Timedelta(minutes=15)
        p = int(np.searchsorted(idx5, np.datetime64(close15)))
        q = None
        for j in range(p, min(p + FILL_CANDLES, len(idx5))):
            if l5[j] <= RL:
                q = j
                break
        if q is None:
            continue
        d = int(ctx.day[q])
        if d in first or not ctx.signal_ok(q):
            continue
        t = bh.run_trade(ctx, q, "SELL", RL, SL_TP, config.SLIPPAGE_MAX_USD)   # long: perdente SELL
        if t is not None and t["result"] in ("SL", "TP"):
            first[d] = t
    return first


def main():
    fix_levels()
    df = fetch_cached(PAGES)
    ctx = bh.Ctx(df)
    m15 = resample(df, "15min")
    A = atr(m15).to_numpy()
    m4 = resample(df, "4h")
    e4 = m4["close"].ewm(span=50, adjust=False).mean().to_numpy()
    base = trades(ctx, df, m15, A, m4, e4, False)
    filt = trades(ctx, df, m15, A, m4, e4, True)
    txt_b, res_b = summarize("FALSO BREAKDOWN", base)
    txt_f, _ = summarize("FALSO BREAKDOWN + H4 (informativo)", filt)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(txt_b)
    print(txt_f)
    ok = False
    if res_b and "VERIFICA" in res_b:
        ok = res_b["VERIFICA"][0] > P0 and res_b["VERIFICA"][1] < ALPHA
    print(f"VERDETTO: {'PASSA' if ok else 'NON PASSA'}")


if __name__ == "__main__":
    main()
