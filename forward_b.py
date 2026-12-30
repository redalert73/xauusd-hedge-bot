# ==========================================
# FORWARD TEST PATTERN B (trend H1 + sweep di swing M15) SUL VIRTUALE
# ==========================================
# Regole congelate, identiche al test trend_m15 (solo pattern B):
#  - Trend H1: ultima candela H1 chiusa. LONG se close > EMA50 H1 e EMA50 in salita rispetto a 3 candele fa. SHORT speculare.
#  - B LONG: candela M15 con minimo sotto l'ultimo swing low M15 confermato e chiusura sopra quello swing.
#    Swing: minimo piu' basso delle 2 candele vicine, confermato dopo 2 candele. SHORT speculare.
#  - Ingresso: apertura della M5 successiva al segnale. Se il prezzo si e' mosso piu' di 2 punti dal close, il segnale non entra.
#  - Spread 0,30 per lato, sfavorevole. Blocco notizie: da 60 min prima a 30 min dopo.
#  - Un segnale al giorno (Roma). Perdente opposto alla strategia (convenzione del bot). SL e TP 2.000$.
#  - Segnali solo da START in poi. Dati gia' visti nel backtest non entrano nel campione.
#  - Verdetto: a 60 segnali risolti, PASSA se quota SL > 47,6% con p < 0,025 (una coda); FALLITO se quota <= 47,6%.
#    Se non decide, si prosegue fino a 100 segnali: PASSA se la quota e' significativa, altrimenti NON PASSA.
#  - Dopo il verdetto il test non registra piu' nuovi segnali.
# Stato: forward_b.csv (cache di GitHub Actions). Report: forward_b_report.txt.

import math
import os
import sys
import time
from zoneinfo import ZoneInfo
import datetime as dt

import numpy as np
import pandas as pd
import requests

import config
import backtest_hedge as bh

START = pd.Timestamp("2026-12-27 00:00")
SAMPLE_CHECK = 60
SAMPLE_MAX = 100
P0 = 0.476
ALPHA = 0.025
SL_USD = 2000.0
TP_USD = 2000.0
SPREAD_USD = 0.30
ENTRY_TOL = 2.0
FETCH = 5000
STATE = "forward_b.csv"
NEWS_CSV = "calendario_news_usa_high.csv"
NEWS_BEFORE = pd.Timedelta(minutes=60)
NEWS_AFTER = pd.Timedelta(minutes=30)
NY = ZoneInfo("America/New_York")
FOMC_DECISIONS = [
    "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14", "2023-07-26", "2023-09-20", "2023-11-01", "2023-12-13",
    "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
    "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-10-28", "2027-12-08",
]
COLS = ["sig_time", "entry_time", "day", "loser", "entry", "status", "result"]


def fix_levels():
    config.TP_USD = TP_USD
    config.TP_POINTS = TP_USD / config.USD_PER_POINT
    config.SL_USD = SL_USD
    config.SL_POINTS = SL_USD / config.USD_PER_POINT
    config.MIN_SL_USD = SL_USD
    config.MAX_SL_USD = SL_USD


def fetch_latest():
    key = os.getenv("TWELVE_DATA_API_KEY")
    if not key:
        sys.exit("TWELVE_DATA_API_KEY mancante.")
    params = {"symbol": config.SYMBOL, "interval": config.TIMEFRAME, "outputsize": FETCH,
              "timezone": "UTC", "apikey": key}
    data = {}
    for attempt in range(3):
        data = requests.get(bh.TD_URL, params=params, timeout=30).json()
        if "values" in data:
            break
        print(f"Tentativo {attempt + 1}: {str(data.get('message'))[:120]}")
        time.sleep(65)
    if "values" not in data:
        sys.exit("Download fallito: nessun dato.")
    part = pd.DataFrame(data["values"])
    part["datetime"] = pd.to_datetime(part["datetime"])
    return bh.clean(part)


def news_times():
    if not os.path.exists(NEWS_CSV):
        raise FileNotFoundError(f"Manca {NEWS_CSV}")
    csv = pd.read_csv(NEWS_CSV)
    ts = list(pd.to_datetime(csv["utc_time"], utc=True).dt.tz_convert(None))
    for d in FOMC_DECISIONS:
        local = dt.datetime.fromisoformat(d).replace(hour=14, tzinfo=NY)
        ts.append(pd.Timestamp(local.astimezone(dt.timezone.utc).replace(tzinfo=None)))
    return np.array(sorted(ts), dtype="datetime64[ns]")


def news_blocked(news, t):
    t = np.datetime64(t)
    k = np.searchsorted(news, t - np.timedelta64(int(NEWS_AFTER.total_seconds()), "s"), side="left")
    return k < len(news) and news[k] <= t + np.timedelta64(int(NEWS_BEFORE.total_seconds()), "s")


def trend_h1_on_m15(df, m15_index):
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


def b_events(df, m15):
    trend = trend_h1_on_m15(df, m15.index)
    la, ha, ca = m15["low"].to_numpy(), m15["high"].to_numpy(), m15["close"].to_numpy()
    last_sh, last_sl = m15_swings(m15)
    n = len(ca)
    b_long = np.zeros(n, bool)
    b_short = np.zeros(n, bool)
    for j in range(5, n):
        if trend[j] == 1 and not np.isnan(last_sl[j - 1]):
            b_long[j] = la[j] < last_sl[j - 1] and ca[j] > last_sl[j - 1]
        if trend[j] == -1 and not np.isnan(last_sh[j - 1]):
            b_short[j] = ha[j] > last_sh[j - 1] and ca[j] < last_sh[j - 1]
    return b_long, b_short


def load_state():
    if os.path.exists(STATE):
        # colonne testo: un "result" vuoto non deve diventare NaN (numero) altrimenti "CHIUSURA" non entra
        st = pd.read_csv(STATE, parse_dates=["sig_time", "entry_time"], keep_default_na=False,
                         dtype={"day": str, "loser": str, "status": str, "result": str})
        return st
    return pd.DataFrame(columns=COLS)


def resolve(st, ctx, idx):
    for k in st.index[st["status"] == "OPEN"]:
        sig = pd.Timestamp(st.at[k, "sig_time"])
        i = int(np.searchsorted(idx, np.datetime64(sig)))
        if i >= len(idx) or idx[i] != np.datetime64(sig):
            continue
        t = bh.run_trade(ctx, i, st.at[k, "loser"], float(st.at[k, "entry"]))
        if t is None:
            continue
        if t["result"] in ("SL", "TP"):
            st.at[k, "status"] = "DONE"
            st.at[k, "result"] = t["result"]
        else:
            st.at[k, "status"] = "AMBIG"
            st.at[k, "result"] = str(t["result"])
    return st


def one_sided(k, n, p0=P0):
    z = (k / n - p0) / math.sqrt(p0 * (1 - p0) / n)
    return 0.5 * math.erfc(z / math.sqrt(2))


def verdict(st):
    done = st[st["status"] == "DONE"].sort_values("sig_time")
    tot = len(done)
    if tot >= SAMPLE_CHECK:
        f = done.head(SAMPLE_CHECK)
        k = int((f["result"] == "SL").sum())
        q, p = k / SAMPLE_CHECK, one_sided(k, SAMPLE_CHECK)
        if q > P0 and p < ALPHA:
            return "PASSA", f"a {SAMPLE_CHECK} segnali: SL {q:.1%}, p = {p:.4f}"
        if q <= P0:
            return "FALLITO", f"a {SAMPLE_CHECK} segnali: SL {q:.1%} <= 47,6%"
    if tot >= SAMPLE_MAX:
        f = done.head(SAMPLE_MAX)
        k = int((f["result"] == "SL").sum())
        q, p = k / SAMPLE_MAX, one_sided(k, SAMPLE_MAX)
        if q > P0 and p < ALPHA:
            return "PASSA", f"a {SAMPLE_MAX} segnali: SL {q:.1%}, p = {p:.4f}"
        return "NON PASSA", f"a {SAMPLE_MAX} segnali: SL {q:.1%}, p = {p:.4f}"
    return None, f"in corso: {tot} segnali risolti su {SAMPLE_CHECK} previsti"


def record(st, ctx, df, m15, lg, sh, news):
    idx = df.index.values
    o, c = ctx.o, ctx.c
    existing = set(pd.to_datetime(st["sig_time"])) if len(st) else set()
    days = set(st["day"]) if len(st) else set()
    rows = []
    for j in np.flatnonzero(lg | sh):
        t_entry = m15.index[j] + pd.Timedelta(minutes=10)
        if t_entry < START:
            continue
        i = int(np.searchsorted(idx, np.datetime64(t_entry)))
        if i + 1 >= len(idx) or idx[i] != np.datetime64(t_entry):
            continue
        sig = pd.Timestamp(idx[i])
        if sig in existing or not ctx.signal_ok(i) or news_blocked(news, idx[i]):
            continue
        p_in = o[i + 1]
        if abs(p_in - c[i]) > ENTRY_TOL:
            continue
        day = str(pd.Timestamp(idx[i]).tz_localize("UTC").tz_convert(config.TIMEZONE).date())
        if day in days:
            continue
        strat = "BUY" if lg[j] else "SELL"
        loser = "SELL" if strat == "BUY" else "BUY"
        e_loser = p_in - SPREAD_USD / 2 if loser == "SELL" else p_in + SPREAD_USD / 2
        rows.append({"sig_time": sig, "entry_time": pd.Timestamp(idx[i + 1]), "day": day,
                     "loser": loser, "entry": round(float(e_loser), 2), "status": "OPEN", "result": ""})
        existing.add(sig)
        days.add(day)
    if rows:
        st = pd.concat([st, pd.DataFrame(rows)], ignore_index=True)
    return st, len(rows)


def main():
    fix_levels()
    df = fetch_latest()
    ctx = bh.Ctx(df)
    idx = df.index.values
    m15 = df.resample("15min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    st = load_state()
    st = resolve(st, ctx, idx)
    v, vtxt = verdict(st)
    last_candle = pd.Timestamp(df.index[-1])
    fomc_max = pd.Timestamp(max(FOMC_DECISIONS))
    new = 0
    if v is None and last_candle <= fomc_max + pd.Timedelta(days=1):
        lg, sh = b_events(df, m15)
        st, new = record(st, ctx, df, m15, lg, sh, news_times())
        st = resolve(st, ctx, idx)
        v, vtxt = verdict(st)
    elif v is None:
        print("ATTENZIONE: decisioni FOMC oltre dicembre 2026 non inserite: nessun nuovo segnale finche' non vengono aggiunte.")
    st.to_csv(STATE, index=False)
    print(f"Ultima candela: {last_candle} (UTC) | nuovi segnali oggi: {new}")
    print(f"Stato: aperti {int((st['status'] == 'OPEN').sum())} | risolti {int((st['status'] == 'DONE').sum())} | "
          f"ambigui {int((st['status'] == 'AMBIG').sum())}")
    print(f"VERDETTO: {v or 'IN CORSO'} ({vtxt})")
    tail = st.tail(5)
    if len(tail):
        print("Ultimi segnali:")
        print(tail.to_string(index=False))


if __name__ == "__main__":
    main()
