# ==========================================
# DIAGNOSTICO FALSO BREAKDOWN M15: conta quante candele superano ogni condizione. Nessun verdetto.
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
#  - Informativo, non nel verdetto: stessa operazione con filtro H1 (EMA50 H1 in salita e close sopra).
# Limiti: ingresso e TP/SL valutati dalla candela successiva al riempimento (come negli altri test);
#  l'impulso e' misurato come escursione massimo-minimo, non come corsa direzionale.

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
import math
import os
import sys
import time

import requests

PAGES = 60
SL_TP = 2000.0
P0 = 0.476
ALPHA = 0.05
MIN_N = 30
TRAIN_FRAC = 0.6
CACHE = "m5_cache.csv"


def wilson(k, n, z=1.96):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def one_sided_vs(k, n, p0=P0):
    z = (k / n - p0) / math.sqrt(p0 * (1 - p0) / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def fix_levels():
    """SL e TP fissi a 2.000$ per tutto il test."""
    config.TP_USD = SL_TP
    config.TP_POINTS = SL_TP / config.USD_PER_POINT
    config.SL_USD = SL_TP
    config.SL_POINTS = SL_TP / config.USD_PER_POINT
    config.MIN_SL_USD = SL_TP
    config.MAX_SL_USD = SL_TP


def fetch_cached(pages):
    """Scarica solo le candele nuove rispetto al cache. Senza cache: fino a `pages` pagine (circa 65 minuti)."""
    key = os.getenv("TWELVE_DATA_API_KEY")
    if not key:
        sys.exit("TWELVE_DATA_API_KEY mancante.")
    cache = pd.read_csv(CACHE, index_col=0, parse_dates=True) if os.path.exists(CACHE) else None
    frames, end, reached = [], None, False
    for k in range(pages):
        params = {"symbol": config.SYMBOL, "interval": config.TIMEFRAME, "outputsize": 5000,
                  "timezone": "UTC", "apikey": key}
        if end:
            params["end_date"] = end
        data = {}
        for attempt in range(3):
            data = requests.get(bh.TD_URL, params=params, timeout=30).json()
            if "values" in data:
                break
            print(f"Pagina {k + 1} tentativo {attempt + 1}: {str(data.get('message'))[:120]}")
            time.sleep(65)
        if "values" not in data:
            print(f"Interrompo il download alla pagina {k + 1}.")
            break
        part = pd.DataFrame(data["values"])
        part["datetime"] = pd.to_datetime(part["datetime"])
        frames.append(part)
        print(f"Pagina {k + 1}: {len(part)} candele fino a {part['datetime'].min()}")
        if cache is not None and part["datetime"].min() <= cache.index.max():
            reached = True
            break
        end = (part["datetime"].min() - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(65)
    if not frames:
        sys.exit("Nessun dato scaricato.")
    new = bh.clean(pd.concat(frames))
    if cache is not None and reached:
        df = pd.concat([cache, new])
        df = df[~df.index.duplicated(keep="last")].sort_index()
        print(f"Cache: {len(cache)} candele, nuove {len(new)}, totale {len(df)}")
    else:
        df = new
        print("Cache assente o non collegabile: uso solo i dati scaricati.")
    df.to_csv(CACHE)
    return df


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


def h1_bull(t, m4, e4):
    """Filtro informativo: ultima candela H1 chiusa con close sopra EMA50 e EMA50 in salita."""
    pos = np.searchsorted(m4.index.values, np.datetime64(t - pd.Timedelta(hours=1)), side="right") - 1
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
        if use_h4 and not h1_bull(t15[k], m4, e4):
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


def stages_at(k, H, L, C, A):
    out = {"range": False, "impulse": False, "touches": False, "trigger": False, "RL": None}
    a = A[k - 1]
    if not np.isfinite(a) or a <= 0 or k - RANGE_CANDLES - IMPULSE_CANDLES < 0:
        return out
    w = slice(k - RANGE_CANDLES, k)
    imp = slice(k - RANGE_CANDLES - IMPULSE_CANDLES, k - RANGE_CANDLES)
    RH, RL = H[w].max(), L[w].min()
    out["RL"] = RL
    out["range"] = bool(RH - RL <= RANGE_MAX_ATR * a)
    out["impulse"] = bool(H[imp].max() - L[imp].min() >= IMPULSE_ATR * a)
    out["touches"] = bool(np.sum(H[w] >= RH - TOUCH_ATR * a) >= TOUCHES_MIN
                          and np.sum(L[w] <= RL + TOUCH_ATR * a) >= TOUCHES_MIN)
    out["trigger"] = bool(L[k] < RL and C[k] >= RL)
    return out


def diagnose(ctx, df, m15, A, m4, e4):
    idx5 = df.index.values
    l5 = df["low"].to_numpy()
    H, L, C = m15["high"].to_numpy(), m15["low"].to_numpy(), m15["close"].to_numpy()
    t15 = m15.index
    indiv = {"range": 0, "impulse": 0, "touches": 0, "trigger": 0}
    seq = {"range": 0, "impulse": 0, "touches": 0, "trigger": 0, "fill": 0, "fill+H1": 0, "signal_ok": 0, "primo del giorno": 0}
    seen = set()
    total = 0
    for k in range(RANGE_CANDLES + IMPULSE_CANDLES + ATR_N + 1, len(m15)):
        total += 1
        s = stages_at(k, H, L, C, A)
        for key in indiv:
            if s[key]:
                indiv[key] += 1
        if not s["range"]:
            continue
        seq["range"] += 1
        if not s["impulse"]:
            continue
        seq["impulse"] += 1
        if not s["touches"]:
            continue
        seq["touches"] += 1
        if not s["trigger"]:
            continue
        seq["trigger"] += 1
        RL = s["RL"]
        p = int(np.searchsorted(idx5, np.datetime64(t15[k] + pd.Timedelta(minutes=15))))
        q = None
        for j in range(p, min(p + FILL_CANDLES, len(idx5))):
            if l5[j] <= RL:
                q = j
                break
        if q is None:
            continue
        seq["fill"] += 1
        if h1_bull(t15[k], m4, e4):
            seq["fill+H1"] += 1
        if not ctx.signal_ok(q):
            continue
        seq["signal_ok"] += 1
        d = int(ctx.day[q])
        if d in seen:
            continue
        seen.add(d)
        seq["primo del giorno"] += 1
    return total, indiv, seq


def main():
    fix_levels()
    df = fetch_cached(PAGES)
    ctx = bh.Ctx(df)
    m15 = resample(df, "15min")
    A = atr(m15).to_numpy()
    m4 = resample(df, "1h")
    e4 = m4["close"].ewm(span=50, adjust=False).mean().to_numpy()
    total, indiv, seq = diagnose(ctx, df, m15, A, m4, e4)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(f"Candele M15 valutate: {total}")
    print("Condizione presa da sola (quante candele la superano):")
    for key, v in indiv.items():
        print(f"  {key}: {v} ({v / total:.2%})")
    print("Imbuto in sequenza (quante restano dopo ogni passaggio):")
    for key, v in seq.items():
        print(f"  {key}: {v}")


if __name__ == "__main__":
    main()
