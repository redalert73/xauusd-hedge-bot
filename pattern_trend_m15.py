# ==========================================
# TEST TREND H1 + PATTERN M15 (A: ritracciamento su EMA20 + engulfing; B: sweep di uno swing)
# ==========================================
# Regole fissate PRIMA dei dati (nessuna variante):
#  - Trend H1: ultima candela H1 chiusa. LONG se chiusura > EMA50(H1) e EMA50 in salita (rispetto a 3 candele fa).
#    SHORT speculare. Nessun trend chiaro = nessun segnale.
#  - A (LONG): candela M15 con minimo <= EMA20(M15), chiusura > EMA20, engulfing rialzista
#    (corpo che avvolge la candela rossa precedente). SHORT speculare.
#  - B (LONG): candela M15 con minimo sotto l'ultimo swing low M15 confermato e chiusura sopra quello swing.
#    Swing: minimo piu' basso delle 2 candele vicine, confermato dopo 2 candele. SHORT speculare.
#  - Ingresso alla chiusura della candela M15 (ultima M5 della candela).
#  - Direzione della strategia = trend H1. Perdente = direzione OPPOSTA (convenzione del bot).
#    Geometria fissa del progetto: SL 2.000$ e TP 2.000$ misurati dall'ingresso.
#    Osservazione secondaria (solo informativa, non entra nel verdetto): perdente nella stessa direzione.
#  - Un evento al giorno per pattern. Scelta sul primo 60% dei trade, verifica sull'ultimo 40%.
# PASSA se per A o per B la verifica ha quota SL > 47,6% con p < 0,025 (una coda, due pattern) e n >= 30.
#
# VERSIONE 2 (correzione dopo v1, da dichiarare nel confronto):
#  - Ingresso come nel bot: all'apertura della M5 successiva al segnale (5 minuti dopo).
#    Se il prezzo si e' gia' mosso piu' di ENTRY_TOL dal close del segnale, il segnale non entra
#    (equivale a /noneseguito e non conta tra i segnali del giorno).
#  - Spread di prova SPREAD_USD per lato, sfavorevole all'ingresso (da validare con il broker).
#  - Filtro notizie APPLICATO: nessun segnale da 60 minuti prima a 30 minuti dopo ogni notizia USA ad alto impatto.
#    Notizie: calendario_news_usa_high.csv (FRED, rilasci) + decisioni FOMC (14:00 New York) in FOMC_DECISIONS.
#    Gli orari dei rilasci FRED sono standard (08:30 NY), non quelli reali registrati.

import datetime as dt
import math
import os
import sys
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

import config
import backtest_hedge as bh

PAGES = 60
SL_USD = 2000.0
TP_USD = 2000.0
P0 = 0.476
TRAIN_FRAC = 0.6
ALPHA = 0.025            # 0,05 diviso due pattern
MIN_N = 30
SPREAD_USD = 0.30        # spread di prova, per lato (da validare con il broker)
ENTRY_TOL = 2.0          # tolleranza prezzo: come la soglia di 2 punti del bot
NEWS_CSV = "calendario_news_usa_high.csv"   # prodotto da news_download.py
NEWS_BEFORE = pd.Timedelta(minutes=60)
NEWS_AFTER = pd.Timedelta(minutes=30)
NY = ZoneInfo("America/New_York")
# Decisioni FOMC (ore 14:00 New York). Date da fonte Fed, 2023 da verificare sul sito.
FOMC_DECISIONS = [
    "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14", "2023-07-26", "2023-09-20", "2023-11-01", "2023-12-13",
    "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
]


def news_times():
    """Istanti UTC (senza fuso) di tutte le notizie: calendario FRED + FOMC."""
    if not os.path.exists(NEWS_CSV):
        raise FileNotFoundError(f"Manca {NEWS_CSV}: senza calendario il test non puo' girare")
    csv = pd.read_csv(NEWS_CSV)
    ts = list(pd.to_datetime(csv["utc_time"], utc=True).dt.tz_convert(None))
    for d in FOMC_DECISIONS:
        local = dt.datetime.fromisoformat(d).replace(hour=14, tzinfo=NY)
        ts.append(pd.Timestamp(local.astimezone(dt.timezone.utc).replace(tzinfo=None)))
    return np.array(sorted(ts), dtype="datetime64[ns]")


def news_blocked(news, t):
    """Blocco come nel bot: nessun segnale da NEWS_BEFORE prima a NEWS_AFTER dopo la notizia."""
    t = np.datetime64(t)
    k = np.searchsorted(news, t - np.timedelta64(int(NEWS_AFTER.total_seconds()), "s"), side="left")
    return k < len(news) and news[k] <= t + np.timedelta64(int(NEWS_BEFORE.total_seconds()), "s")


def one_sided_vs(k, n, p0=P0):
    z = (k / n - p0) / math.sqrt(p0 * (1 - p0) / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def wilson(k, n, z=1.96):
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def trend_h1_on_m15(df, m15_index):
    """Trend H1 per ogni candela M15: usa solo l'ultima candela H1 GIA' CHIUSA (nessun lookahead)."""
    h1 = df.resample("1h", label="left", closed="left").agg({"close": "last"}).dropna()
    ema50 = h1["close"].ewm(span=50, adjust=False).mean()
    slope_up = ema50 > ema50.shift(3)
    slope_dn = ema50 < ema50.shift(3)
    trend_h1 = np.where((h1["close"] > ema50) & slope_up, 1,
                        np.where((h1["close"] < ema50) & slope_dn, -1, 0))
    h1_end = (h1.index + pd.Timedelta(hours=1)).values
    pos = np.searchsorted(h1_end, m15_index.values, side="right") - 1
    out = np.zeros(len(m15_index), dtype=int)
    ok = pos >= 0
    out[ok] = trend_h1[pos[ok]]
    return out


def m15_swings(m15):
    """Ultimo swing high e low CONFERMATI entro ogni candela M15 (nessun lookahead)."""
    h, l = m15["high"].to_numpy(), m15["low"].to_numpy()
    n = len(h)
    last_sh = np.full(n, np.nan)
    last_sl = np.full(n, np.nan)
    cur_sh = cur_sl = np.nan
    for j in range(4, n):
        k = j - 2
        if h[k] > max(h[k - 2], h[k - 1], h[k + 1], h[k + 2]):
            cur_sh = h[k]
        if l[k] < min(l[k - 2], l[k - 1], l[k + 1], l[k + 2]):
            cur_sl = l[k]
        last_sh[j] = cur_sh
        last_sl[j] = cur_sl
    return last_sh, last_sl


def events(df, m15):
    """Eventi per pattern: array booleani LONG e SHORT su M15, per A e per B."""
    o, h, l, c = m15["open"], m15["high"], m15["low"], m15["close"]
    ema20 = c.ewm(span=20, adjust=False).mean().to_numpy()
    trend = trend_h1_on_m15(df, m15.index)
    oa, ha, la, ca = o.to_numpy(), h.to_numpy(), l.to_numpy(), c.to_numpy()
    n = len(ca)
    bull_eng = np.zeros(n, bool)
    bear_eng = np.zeros(n, bool)
    for j in range(1, n):
        pc, po = ca[j - 1], oa[j - 1]
        bull_eng[j] = (pc < po) and (ca[j] > oa[j]) and (oa[j] <= pc) and (ca[j] >= po)
        bear_eng[j] = (pc > po) and (ca[j] < oa[j]) and (oa[j] >= pc) and (ca[j] <= po)
    a_long = (trend == 1) & (la <= ema20) & (ca > ema20) & bull_eng
    a_short = (trend == -1) & (ha >= ema20) & (ca < ema20) & bear_eng
    last_sh, last_sl = m15_swings(m15)
    b_long = np.zeros(n, bool)
    b_short = np.zeros(n, bool)
    for j in range(5, n):
        if trend[j] == 1 and not np.isnan(last_sl[j - 1]):
            b_long[j] = la[j] < last_sl[j - 1] and ca[j] > last_sl[j - 1]
        if trend[j] == -1 and not np.isnan(last_sh[j - 1]):
            b_short[j] = ha[j] > last_sh[j - 1] and ca[j] < last_sh[j - 1]
    return {"A": (a_long, a_short), "B": (b_long, b_short)}


def analyze(df):
    config.TP_USD = TP_USD
    config.TP_POINTS = TP_USD / config.USD_PER_POINT
    ctx = bh.Ctx(df)
    m15 = df.resample("15min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    ev = events(df, m15)
    idx = df.index.values
    rome_day = df.index.tz_localize("UTC").tz_convert(config.TIMEZONE).date

    out, verdict_ok = [], False
    news = news_times()
    out.append(f"Versione 3 | ingresso all'apertura della M5 successiva, tolleranza {ENTRY_TOL}, "
               f"spread {SPREAD_USD}/lato | notizie: {len(news)} eventi, blocco -{NEWS_BEFORE} / +{NEWS_AFTER}")
    for name, (lg, sh) in ev.items():
        rows, seen = [], set()
        bloccati = 0
        for j in np.flatnonzero(lg | sh):
            t_entry = m15.index[j] + pd.Timedelta(minutes=10)     # ultima M5 della candela M15
            i = int(np.searchsorted(idx, np.datetime64(t_entry)))
            if i + 1 >= len(idx) or idx[i] != np.datetime64(t_entry) or not ctx.signal_ok(i):
                continue
            if news_blocked(news, idx[i]):                        # notizia vicina: il bot non invia
                bloccati += 1
                continue
            p_in = ctx.o[i + 1]                                  # apertura 5 minuti dopo il segnale
            if abs(p_in - ctx.c[i]) > ENTRY_TOL:                 # prezzo scappato: non eseguito
                continue
            d = rome_day[i]
            if d in seen:
                continue
            strat = "BUY" if lg[j] else "SELL"
            loser = "SELL" if strat == "BUY" else "BUY"       # convenzione del bot: perdente opposto
            # spread sfavorevole: SELL entra sul bid (-spread/2), BUY sull'ask (+spread/2)
            e_loser = p_in - SPREAD_USD / 2 if loser == "SELL" else p_in + SPREAD_USD / 2
            e_strat = p_in - SPREAD_USD / 2 if strat == "SELL" else p_in + SPREAD_USD / 2
            t1 = bh.run_trade(ctx, i, loser, e_loser, SL_USD, config.SLIPPAGE_MAX_USD)
            if t1 is None or t1["result"] not in ("SL", "TP"):
                continue
            t2 = bh.run_trade(ctx, i, strat, e_strat, SL_USD, config.SLIPPAGE_MAX_USD)
            same_sl = t2 is not None and t2["result"] == "SL"
            seen.add(d)
            rows.append((pd.Timestamp(d), t1["result"] == "SL", same_sl))
        tr = pd.DataFrame(rows, columns=["date", "sl", "sl_same"]).sort_values("date")
        if tr.empty:
            out.append(f"Pattern {name}: nessun evento risolto.")
            continue
        out.append(f"Pattern {name}: segnali bloccati da notizie {bloccati}")
        out.append(f"Pattern {name}: eventi {len(tr)} | SL prima del TP (perdente opposto) {tr['sl'].mean():.1%} "
                   f"| info: perdente stessa direzione {tr['sl_same'].mean():.1%}")
        cut = int(len(tr) * TRAIN_FRAC)
        for label, part in (("SCELTA", tr.iloc[:cut]), ("VERIFICA", tr.iloc[cut:])):
            n = len(part)
            if n < MIN_N:
                out.append(f"  {label}: campioni insufficienti (n={n})")
                continue
            k = int(part["sl"].sum())
            lo, hi = wilson(k, n)
            p = one_sided_vs(k, n)
            out.append(f"  {label}: SL {k / n:.1%} (n={n}, IC95 {lo:.1%}-{hi:.1%}) | p vs 47,6% = {p:.4f}")
            if label == "VERIFICA" and k / n > P0 and p < ALPHA:
                verdict_ok = True
    out.append(f"VERDETTO: {'PASSA' if verdict_ok else 'NON PASSA'}")
    return "\n".join(out)


CACHE = "m5_cache.csv"   # dati M5 gia' scaricati: riusati dalle run successive (cache di GitHub Actions)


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
            reached = True           # le candele nuove arrivano fino a quelle gia' in cache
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


def main():
    df = fetch_cached(PAGES)
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(analyze(df))


if __name__ == "__main__":
    main()
