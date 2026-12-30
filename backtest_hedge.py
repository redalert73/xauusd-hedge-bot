# ==========================================
# BACKTEST HEDGE XAU/USD - DATI REALI TWELVE DATA
# ==========================================
# Misura una cosa sola: quante volte la gamba PERDENTE tocca lo SL (2.200$)
# prima del TP (2.000$), con le stesse regole del bot live.
#
# Uso:
#   python backtest_hedge.py --pages 6            # parametri attuali della strategia
#   python backtest_hedge.py --pages 6 --optimize # ricerca parametri + verifica fuori campione
#   python backtest_hedge.py --csv dati.csv       # dati da file (datetime,open,high,low,close, UTC)
#
# Riferimento da battere: un ingresso senza alcun criterio tocca lo SL per primo
# solo ~47.6% delle volte (il TP e' piu' vicino dello SL). Un risultato
# non chiaramente sopra questa soglia, fuori campione, NON e' un vantaggio.

import argparse
from datetime import time
import itertools
import math
import os
import time as _time

import numpy as np
import pandas as pd
import requests

import config
import hedge_core as core
from strategies import strategy_hedge

TD_URL = "https://api.twelvedata.com/time_series"
MIN_TRADES_TRAIN = 30


# ---------- dati ----------
def fetch_history(pages):
    api_key = os.getenv("TWELVE_DATA_API_KEY")
    if not api_key:
        raise SystemExit("TWELVE_DATA_API_KEY mancante.")
    frames, end = [], None
    for k in range(pages):
        params = {
            "symbol": config.SYMBOL, "interval": config.TIMEFRAME, "outputsize": 5000,
            "timezone": "UTC", "apikey": api_key,
        }
        if end:
            params["end_date"] = end
        data = requests.get(TD_URL, params=params, timeout=30).json()
        if data.get("status") == "error" or "values" not in data:
            print(f"Pagina {k + 1}: {data.get('code')} {data.get('message')}")
            break
        part = pd.DataFrame(data["values"])
        part["datetime"] = pd.to_datetime(part["datetime"])
        frames.append(part)
        end = (part["datetime"].min() - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        print(f"Pagina {k + 1}/{pages}: {len(part)} candele fino a {part['datetime'].min()}")
        if k < pages - 1:
            _time.sleep(10)  # limite piano gratuito: 8 richieste/minuto (margine per il bot live)
    if not frames:
        raise SystemExit("Nessun dato scaricato.")
    return clean(pd.concat(frames))


def clean(df):
    df = df.copy()
    df["datetime"] = pd.to_datetime(df["datetime"])
    df = df.drop_duplicates("datetime").set_index("datetime").sort_index()
    for col in ("open", "high", "low", "close", "volume"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])
    now_utc = pd.Timestamp.now(tz="UTC").tz_localize(None)
    if len(df) and df.index[-1] + pd.Timedelta(minutes=core.CANDLE_MIN) > now_utc:
        df = df.iloc[:-1]
    return df[[c for c in ("open", "high", "low", "close", "volume") if c in df.columns]]


# ---------- contesto numerico (veloce) ----------
class Ctx:
    def __init__(self, df):
        self.df = df
        rome = df.index.tz_localize("UTC").tz_convert(config.TIMEZONE)
        self.o = df["open"].to_numpy()
        self.h = df["high"].to_numpy()
        self.l = df["low"].to_numpy()
        self.c = df["close"].to_numpy()
        self.day = (rome.year * 10000 + rome.month * 100 + rome.day).to_numpy()
        self.wd = rome.dayofweek.to_numpy()   # 0=lunedi ... 6=domenica (il live non lavora sab/dom)
        self.mins = (rome.hour * 60 + rome.minute).to_numpy()
        self.n = len(df)
        self.pos = {ts: i for i, ts in enumerate(df.index)}
        self.start_m = config.SIGNAL_START.hour * 60 + config.SIGNAL_START.minute
        self.end_m = config.SIGNAL_END.hour * 60 + config.SIGNAL_END.minute
        self.close_m = config.FORCE_CLOSE.hour * 60 + config.FORCE_CLOSE.minute

    def signal_ok(self, i):
        end_m = self.mins[i] + core.CANDLE_MIN  # la candela chiude 5 minuti dopo l'inizio
        return self.wd[i] < 5 and self.start_m <= end_m < self.end_m


def run_trade(ctx, i, loser, entry, sl_usd=None, slip_usd=None):
    """Stesse regole del live. Parte dalla candela successiva al segnale."""
    for j in range(i + 1, ctx.n):
        if ctx.day[j] != ctx.day[i] or ctx.mins[j] >= ctx.close_m:
            exit_price = ctx.o[j] if ctx.day[j] == ctx.day[i] else ctx.c[j - 1]
            return {"i": i, "exit_i": j, "loser": loser, "result": "CHIUSURA", "slip": False,
                    "pnl": core.pnl_usd(loser, entry, exit_price), "sl_usd": sl_usd or config.SL_USD}
        outcome, slip, _ = core.step_outcome(loser, entry, ctx.h[j], ctx.l[j], sl_usd, slip_usd)
        if outcome:
            pnl = -(sl_usd or config.SL_USD) if outcome == "SL" else config.TP_USD  # AMBIGUO = caso peggiore
            return {"i": i, "exit_i": j, "loser": loser, "result": outcome, "slip": slip, "pnl": pnl,
                    "sl_usd": sl_usd or config.SL_USD}
    return None  # i dati finiscono prima dell'esito


def simulate(ctx, signals, max_per_day=None, overlap=False):
    max_per_day = config.MAX_SIGNALS_PER_DAY if max_per_day is None else max_per_day
    trades, last_exit, per_day = [], -1, {}
    for ts, loser, price in signals:
        i = ctx.pos[ts]
        if (i <= last_exit and not overlap) or not ctx.signal_ok(i):
            continue
        d = ctx.day[i]
        if max_per_day and per_day.get(d, 0) >= max_per_day:
            continue
        t = run_trade(ctx, i, loser, price)
        if t is None:
            continue
        per_day[d] = per_day.get(d, 0) + 1
        last_exit = t["exit_i"]
        trades.append(t)
    return trades


def baseline(ctx, start_i=0, end_i=None, step=12):
    """Ingressi 'ciechi' ogni 12 candele, entrambe le direzioni, stesse regole di uscita."""
    end_i = ctx.n if end_i is None else end_i
    trades = []
    for i in range(max(start_i, strategy_hedge.MIN_BARS), end_i, step):
        if not ctx.signal_ok(i):
            continue
        for loser in ("BUY", "SELL"):
            t = run_trade(ctx, i, loser, ctx.c[i])
            if t:
                trades.append(t)
    return trades


# ---------- statistiche ----------
def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return centre - half, centre + half


def summarize(trades):
    n = len(trades)
    c = {k: sum(1 for t in trades if t["result"] == k) for k in ("SL", "TP", "AMBIGUO", "CHIUSURA")}
    decided = c["SL"] + c["TP"] + c["AMBIGUO"]
    lo, hi = wilson(c["SL"], decided)
    return {
        "n": n, **c, "decided": decided,
        "sl_rate": c["SL"] / decided if decided else 0.0,
        "ci": (lo, hi),
        "slip": sum(1 for t in trades if t["slip"]),
        "pnl_loser": sum(t["pnl"] for t in trades),
    }


def line(label, s):
    if s["n"] == 0:
        return f"{label}: nessun trade"
    return (f"{label}: {s['n']} trade | SL {s['SL']} TP {s['TP']} ambigui {s['AMBIGUO']} chiusura {s['CHIUSURA']} | "
            f"SL-first {s['sl_rate']*100:.1f}% (IC95 {s['ci'][0]*100:.1f}-{s['ci'][1]*100:.1f}) | "
            f"slippage oltre limite: {s['slip']} | P&L perdente {core.fmt_usd(s['pnl_loser'], True)}")


# ---------- vista giornaliera (obiettivo: almeno un SL al giorno) ----------
def daily_view(ctx, trades):
    """Giorni di mercato (finestra segnali) in cui lo SL virtuale viene toccato almeno una volta.

    I giorni senza alcun segnale contano come obiettivo mancato.
    """
    all_days = {int(ctx.day[i]) for i in range(ctx.n) if ctx.signal_ok(i)}
    by_day = {}
    for t in trades:
        by_day.setdefault(int(ctx.day[t["i"]]), []).append(t)
    days = len(all_days)
    hit = sum(1 for ts in by_day.values() if any(t["result"] == "SL" for t in ts))
    ge = sum(1 for ts in by_day.values() if len(ts) >= config.TARGET_SIGNALS_PER_DAY)
    n_sig = sum(len(v) for v in by_day.values())
    real = -sum(t["pnl"] for t in trades) * config.MIRROR_LOT_RATIO
    lo, hi = wilson(hit, days)
    return {"days": days, "hit": hit, "rate": hit / days if days else 0.0, "ci": (lo, hi),
            "real": real, "avg_sig": n_sig / days if days else 0.0, "ge_target": ge}


def daily_line(label, d):
    if d["days"] == 0:
        return f"{label}: nessun giorno di mercato"
    return (f"{label}: {d['days']} giorni | SL raggiunto in {d['hit']} "
            f"({d['rate']*100:.0f}%, IC95 {d['ci'][0]*100:.0f}-{d['ci'][1]*100:.0f}) | "
            f"segnali/giorno {d['avg_sig']:.1f}, giorni con >={config.TARGET_SIGNALS_PER_DAY}: {d['ge_target']} | "
            f"P&L speculare reale (lotti x{config.MIRROR_LOT_RATIO:g}) {core.fmt_usd(d['real'], True)}")


def blind_signals(ctx, step=36, seed=0):
    """Segnali 'ciechi' (direzione casuale) per un riferimento giornaliero onesto.
    step=36 candele = uno ogni 3 ore, cioe' circa 4-5 al giorno: stessa quantita' di tentativi."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(strategy_hedge.MIN_BARS, ctx.n, step):
        if ctx.signal_ok(i):
            out.append((ctx.df.index[i], "BUY" if rng.random() < 0.5 else "SELL", ctx.c[i]))
    return out


def paced_signals(ctx, df, params=None, start_i=0):
    """Replica ESATTA della logica live: ritmo target, livelli di rilassamento, distanza minima, tetto."""
    frames = [strategy_hedge.level_frame(df, lvl, params) for lvl in (0, 1, 2)]
    losers = [f["loser"].to_numpy() for f in frames]
    out, levels, per_day, last_i = [], {}, {}, {}
    gap_candles = -(-config.MIN_SIGNAL_GAP_MIN // core.CANDLE_MIN)
    for i in range(max(start_i, strategy_hedge.MIN_BARS), ctx.n):
        if not ctx.signal_ok(i):
            continue
        d = int(ctx.day[i])
        n = per_day.get(d, 0)
        if config.MAX_SIGNALS_PER_DAY and n >= config.MAX_SIGNALS_PER_DAY:
            continue
        if i - last_i.get(d, -10**9) < gap_candles:
            continue
        top = core.max_relax_level(n, int(ctx.mins[i]) + core.CANDLE_MIN)
        for lvl in range(top + 1):
            if losers[lvl][i]:
                ts = df.index[i]
                out.append((ts, losers[lvl][i], ctx.c[i]))
                levels[ts] = lvl
                per_day[d] = n + 1
                last_i[d] = i
                break
    return out, levels


# ---------- una posizione alla volta ----------
def sequential_trades(ctx, df, params=None, blind=False, seed=0, invert=False):
    """Replica del live con SINGLE_POSITION: un solo trade aperto, stop del giorno dopo uno SL,
    nuovo tentativo solo dopo TP / chiusura, distanza minima e tetto giornaliero.
    blind=True: stessi vincoli ma direzione a caso e ingresso appena si puo' (riferimento)."""
    import random
    rng = random.Random(seed)
    frames = [strategy_hedge.level_frame(df, lvl, params) for lvl in (0, 1, 2)]
    losers = [f["loser"].to_numpy() for f in frames]
    gap_candles = -(-config.MIN_SIGNAL_GAP_MIN // core.CANDLE_MIN)
    p = strategy_hedge._merge(params)
    ef, em = df["close"].ewm(span=p["ema_fast"], adjust=False).mean().to_numpy(), df["close"].ewm(span=p["ema_mid"], adjust=False).mean().to_numpy()
    trend_loser = np.where(ef >= em, "SELL", "BUY")      # il mirror segue il trend, il perdente e' l'opposto
    trades, busy_until, per_day, last_i, done, loss, net = [], -1, {}, {}, set(), {}, {}
    for i in range(max(0, strategy_hedge.MIN_BARS), ctx.n):
        if i < busy_until or not ctx.signal_ok(i):
            continue
        d = int(ctx.day[i])
        sl_pre = core.next_sl_usd(loss.get(d, 0.0), net.get(d, 0.0))
        completion_pre = sl_pre is not None and sl_pre < config.SL_USD - 0.5
        last = getattr(config, "LAST_SIGNAL_TIME", None)
        if (not completion_pre) and last is not None and ctx.mins[i] + core.CANDLE_MIN > last.hour * 60 + last.minute:
            continue          # il limite orario vale per i segnali interi; il completamento (SL piccolo) puo' arrivare fino alle 20:00
        n = per_day.get(d, 0)
        if d in done or (config.MAX_SIGNALS_PER_DAY and n >= config.MAX_SIGNALS_PER_DAY):
            continue
        if i - last_i.get(d, -10**9) < gap_candles:
            continue
        sl_usd = core.next_sl_usd(loss.get(d, 0.0), net.get(d, 0.0))
        if sl_usd is None:
            done.add(d)
            continue
        completion = sl_usd < config.SL_USD - 0.5
        loser = None
        if blind:
            loser = rng.choice(("BUY", "SELL"))
        elif completion:
            loser = losers[2][i] or trend_loser[i]          # completamento: parte subito, direzione dal trend
        else:
            top = core.max_relax_level(n, int(ctx.mins[i]) + core.CANDLE_MIN)
            for lvl in range(top + 1):
                if losers[lvl][i]:
                    loser = losers[lvl][i]
                    break
        if not loser:
            continue
        if invert and not blind:
            loser = "BUY" if loser == "SELL" else "SELL"     # what-if: direzione contraria al segnale
        t = run_trade(ctx, i, loser, ctx.c[i], sl_usd, core.slip_usd_for(net.get(d, 0.0)))
        if t is None:
            continue
        per_day[d] = n + 1
        last_i[d] = i
        busy_until = t["exit_i"]
        t["n"] = n + 1
        trades.append(t)
        t["net_before"] = net.get(d, 0.0)
        net[d] = net.get(d, 0.0) + t["pnl"]
        if t["result"] == "SL":
            loss[d] = loss.get(d, 0.0) + t["sl_usd"]
        target = getattr(config, "DAILY_LOSS_TARGET_USD", 0)
        if target:
            if core.next_sl_usd(loss.get(d, 0.0), net[d]) is None:
                done.add(d)
        elif config.STOP_AFTER_EXECUTION or t["result"] == "SL":
            done.add(d)  # regola attuale: primo trade eseguito e basta. Con STOP_AFTER_EXECUTION=False (solo what-if): stop dopo lo SL, nuovo tentativo dopo TP/chiusura
    return trades


def run_sequential(ctx, df, label, overrides, blind=False):
    if "DAILY_LOSS_TARGET_USD" not in overrides:
        overrides = dict(overrides, DAILY_LOSS_TARGET_USD=0.0)   # confronti storici: "almeno uno SL", senza obiettivo in dollari
    saved = {k: getattr(config, k) for k in overrides}
    for k, v in overrides.items():
        setattr(config, k, v)
    try:
        tr = sequential_trades(ctx, df, blind=blind)
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
    d, sm = daily_view(ctx, tr), summarize(tr)
    first = [t for t in tr if t["n"] == 1]
    first_sl = sum(1 for t in first if t["result"] == "SL")
    tgt = overrides.get("DAILY_LOSS_TARGET_USD", getattr(config, "DAILY_LOSS_TARGET_USD", 0))
    if tgt:
        per = {}
        for t in tr:
            if t["result"] == "SL":
                per[int(ctx.day[t["i"]])] = per.get(int(ctx.day[t["i"]]), 0.0) + t["sl_usd"]
        ok = sum(1 for v in per.values() if v >= tgt - 0.5)
        lo, hi = wilson(ok, d["days"])
        print(f"   {label}: OBIETTIVO {tgt:.0f}$ in {ok}/{d['days']} giorni ({ok/max(d['days'],1)*100:.0f}%, IC95 {lo*100:.0f}-{hi*100:.0f}) | "
              f"{d['avg_sig']:.1f} trade/giorno | TP/giorno {sm['TP']/max(d['days'],1):.1f} | "
              f"giorni con almeno uno SL {d['hit']}")
        return
    print(f"   {label}: SL in {d['hit']}/{d['days']} giorni ({d['rate']*100:.0f}%, IC95 {d['ci'][0]*100:.0f}-{d['ci'][1]*100:.0f}) | "
          f"{d['avg_sig']:.1f} trade/giorno | SL gia' al 1o tentativo {first_sl}/{d['days']} giorni | "
          f"TP/giorno {sm['TP']/max(d['days'],1):.1f} | P&L speculare reale {core.fmt_usd(d['real'], True)}")


def _eval(ctx, df, over, start=None, invert=False):
    """Esegue la simulazione con alcuni parametri cambiati. Ritorna statistiche sull'obiettivo in dollari."""
    strat = over.get("_strategy")                      # parametri della strategia (RSI, EMA...), senza toccare il codice
    over = {k: v for k, v in over.items() if not k.startswith("_")}
    saved = {k: getattr(config, k) for k in over}
    saved_start = ctx.start_m
    for k, v in over.items():
        setattr(config, k, v)
    if start is not None:
        ctx.start_m = start.hour * 60 + start.minute
    try:
        tr = sequential_trades(ctx, df, params=strat, invert=invert)
        tgt = config.DAILY_LOSS_TARGET_USD or config.SL_USD
        all_days = sorted({int(ctx.day[i]) for i in range(ctx.n) if ctx.signal_ok(i)})
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
        ctx.start_m = saved_start
    loss, ntp, ntr, net = {}, {}, {}, {}
    for t in tr:
        d = int(ctx.day[t["i"]])
        ntr[d] = ntr.get(d, 0) + 1
        net[d] = net.get(d, 0.0) + t["pnl"]
        if t["result"] == "SL":
            loss[d] = loss.get(d, 0.0) + t["sl_usd"]
        elif t["result"] == "TP":
            ntp[d] = ntp.get(d, 0) + 1
    ok = {d for d in all_days if loss.get(d, 0.0) >= tgt - 0.5}
    cut = int(len(all_days) * 0.6)
    a, b = all_days[:cut], all_days[cut:]
    rate = lambda ds: (sum(1 for d in ds if d in ok) / len(ds)) if ds else 0.0
    real = -sum(net.values()) * (over.get("MIRROR_LOT_RATIO") or config.MIRROR_LOT_RATIO)
    return {"n": len(all_days), "ok": len(ok), "all": rate(all_days), "old": rate(a), "new": rate(b),
            "trades": sum(ntr.values()) / max(len(all_days), 1),
            "tp2": sum(1 for v in ntp.values() if v >= 2), "close": sum(1 for t in tr if t["result"] == "CHIUSURA"),
            "slip": sum(1 for t in tr if t.get("slip")), "real": real}


def _row(label, r, base=None):
    lo, hi = wilson(r["ok"], r["n"])
    diff = ""
    if base is not None:
        diff = f" | vs attuale {(r['all']-base['all'])*100:+.0f} pt (vecchi {(r['old']-base['old'])*100:+.0f}, recenti {(r['new']-base['new'])*100:+.0f})"
    return (f"   {label:44s} {r['all']*100:3.0f}% (IC95 {lo*100:.0f}-{hi*100:.0f}) | vecchi {r['old']*100:3.0f}% recenti {r['new']*100:3.0f}% | "
            f"trade/g {r['trades']:.1f} | giorni con 2+ TP {r['tp2']:3d} | non risolti {r['close']:3d} | oltre slippage {r['slip']:3d} | "
            f"reale {core.fmt_usd(r['real'], True)}{diff}")


def optimize_report(ctx, df):
    """Ogni leva provata da sola rispetto alla config attuale, con verifica su dati vecchi (60%) e recenti (40%).
    Una modifica e' consigliata solo se migliora in ENTRAMBI i periodi di almeno MIN_GAIN punti."""
    MIN_GAIN = 0.02
    base = _eval(ctx, df, {})
    tgt = config.DAILY_LOSS_TARGET_USD or config.SL_USD
    print(f"\n=== OTTIMIZZAZIONE PARAMETRI (obiettivo {tgt:.0f}$ al giorno; percentuale = giorni in cui e' raggiunto) ===")
    print("   'vecchi' = primo 60% dei giorni, 'recenti' = ultimo 40%. Una modifica vale solo se migliora in tutti e due.")
    print(_row("CONFIG ATTUALE", base))
    h = lambda x: time(x // 60, x % 60)
    groups = [
        ("Inizio segnali", "SIGNAL_START", [(f"inizio {t:%H:%M}", {}, t) for t in (time(6, 0), time(6, 30), time(7, 0), time(8, 0))]),
        ("Ultimo segnale", "LAST_SIGNAL_TIME", [(f"ultimo segnale {x}:00", {"LAST_SIGNAL_TIME": time(x, 0)}, None) for x in (14, 15, 16, 17, 18)]),
        ("Segnali massimi al giorno", "MAX_SIGNALS_PER_DAY",
         [(f"max {x} segnali", {"MAX_SIGNALS_PER_DAY": x, "TARGET_SIGNALS_PER_DAY": min(x, config.TARGET_SIGNALS_PER_DAY)}, None) for x in (2, 3, 4, 5)]),
        ("Distanza minima tra segnali", "MIN_SIGNAL_GAP_MIN", [(f"distanza {x} min", {"MIN_SIGNAL_GAP_MIN": x}, None) for x in (5, 10, 20, 30)]),
        ("Filtri dei segnali", "BASE_RELAX_LEVEL", [(f"livello {x}" + (" (partenza subito)" if x == 2 else ""), {"BASE_RELAX_LEVEL": x}, None) for x in (0, 1, 2)]),
        ("Stop loss (l'obiettivo giornaliero resta fisso; con SL piu' piccolo serve un completamento)", "SL_USD",
         [(f"SL {x}$" + (f" + completamento, max {config.MAX_SIGNALS_PER_DAY + 1} segnali" if x < tgt else ""), dict({"SL_USD": float(x), "SL_POINTS": x / config.USD_PER_POINT},
                **({"MAX_SIGNALS_PER_DAY": config.MAX_SIGNALS_PER_DAY + 1} if x < tgt else {})), None)
          for x in (1500, 1800, 2000, 2200) if x < config.SLIPPAGE_MAX_USD - 100]),
        ("Strategia: parametri RSI ed EMA (nessuna modifica al codice)", "STRATEGY", [
            ("RSI 80/20", {"_strategy": {"rsi_hi": 80, "rsi_rev": 20}}, None),
            ("EMA 20/50/200", {"_strategy": {"ema_fast": 20, "ema_mid": 50, "ema_trend": 200}}, None),
            ("RSI 80/20 + EMA 20/50/200", {"_strategy": {"rsi_hi": 80, "rsi_rev": 20, "ema_fast": 20, "ema_mid": 50, "ema_trend": 200}}, None),
        ]),
        ("Take profit", "TP_USD", [(f"TP {x}$", {"TP_USD": float(x), "TP_POINTS": x / config.USD_PER_POINT}, None) for x in (2000, 2100, 2200)]),   # limite scelto: TP tra 2.000$ e 2.200$
    ]
    best = {}
    for title, key, variants in groups:
        print(f"\n   -- {title} --")
        cand = None
        for label, over, start in variants:
            r = _eval(ctx, df, over, start)
            print(_row(label, r, base))
            if r["old"] - base["old"] >= MIN_GAIN and r["new"] - base["new"] >= MIN_GAIN:
                score = min(r["old"] - base["old"], r["new"] - base["new"])
                if cand is None or score > cand[0]:
                    cand = (score, label, over, start)
        if cand:
            best[key] = cand
    print("\n   -- Direzione --")
    print(_row("contraria al segnale (what-if)", _eval(ctx, df, {}, invert=True), base))
    print("   Se la direzione contraria non e' chiaramente meglio in entrambi i periodi, il segnale non ha vantaggio: e' normale.")

    print("\n=== COMBINAZIONE CONSIGLIATA ===")
    if not best:
        print("   Nessuna modifica migliora in entrambi i periodi: tieni la config attuale.")
        return
    over, start = {}, None
    for key, (_, label, o, s_) in best.items():
        over.update(o)
        start = s_ if s_ is not None else start
        print(f"   {label}")
    comb = _eval(ctx, df, over, start)
    print(_row("COMBINAZIONE", comb, base))
    if comb["old"] - base["old"] >= MIN_GAIN and comb["new"] - base["new"] >= MIN_GAIN:
        print("   Regge in entrambi i periodi. Righe da mettere in config.py:")
        if start is not None:
            print(f"     SIGNAL_START = time({start.hour}, {start.minute})")
        for k, v in over.items():
            if k.endswith("_POINTS") or k.startswith("_"):
                continue
            val = f"time({v.hour}, {v.minute})" if isinstance(v, time) else repr(v)
            print(f"     {k} = {val}")
    else:
        print("   Insieme non regge in entrambi i periodi: applica solo la singola modifica con il guadagno piu' stabile, o nessuna.")


def _challenge_sim(day_paths, cost=35.0, n=4000, seed=1):
    """Ricampiona i giorni reali (con il percorso dentro la giornata) e simula le due challenge:
    fase 1 obiettivo +8.000, fase 2 +5.000, perdita massima -10.000. Ritorna (% bruciato, giorni mediani)."""
    import random
    if not day_paths:
        return 0.0, 0
    rng = random.Random(seed)
    burned, days_list = 0, []
    for _ in range(n):
        total_days = 0
        res = None
        for target in (8000.0, 5000.0):
            v = 0.0
            for _d in range(400):
                total_days += 1
                path = rng.choice(day_paths)
                base = v
                for k, cum in enumerate(path, 1):
                    v = base + cum - cost * k
                    if v <= -10000:
                        res = "burn"; break
                    if v >= target:
                        res = "pass"; break
                if res:
                    break
            if res == "burn":
                burned += 1; days_list.append(total_days); break
            if res != "pass":
                break
            res = None
    days_list.sort()
    return burned / n, (days_list[len(days_list) // 2] if days_list else 0)


def net_target_report(ctx, df):
    """Obiettivo giornaliero NETTO (TP compresi) con SL adattato, confrontato con l'obiettivo lordo attuale."""
    tgt = getattr(config, "DAILY_LOSS_TARGET_USD", 0) or config.SL_USD
    print(f"\n=== OBIETTIVO NETTO: chiudere la giornata a -{tgt:,.0f}$ contando anche i TP (SL adattato) ===".replace(",", "."))
    print(f"   Limite giornaliero: il saldo del giorno non deve mai scendere sotto -{config.SLIPPAGE_MAX_USD:,.0f}$ "
          "(l'avviso del singolo trade si sposta con il saldo).".replace(",", "."))
    print("   Le probabilita' delle challenge ricampionano i giorni reali (fase 1 +8.000, fase 2 +5.000, perdita max -10.000, costi 35$/trade).")
    variants = [("LORDO (somma dei soli SL, attuale)", {"DAILY_TARGET_MODE": "lordo"})]
    for mx in (3, 5):
        for cap in (2000.0, 4000.0, 6000.0):   # 2.000 = SL sempre 2.000, si continua finche' il saldo e' -2.000
            variants.append((f"NETTO max {mx} segnali, " + ("SL sempre 2.000$" if cap <= 2000 else f"SL max {core.fmt_usd(cap)}"),
                             {"DAILY_TARGET_MODE": "netto", "MAX_SL_USD": cap, "MAX_SIGNALS_PER_DAY": mx,
                              "TARGET_SIGNALS_PER_DAY": min(mx, config.TARGET_SIGNALS_PER_DAY)}))
    all_days = sorted({int(ctx.day[i]) for i in range(ctx.n) if ctx.signal_ok(i)})
    cut = int(len(all_days) * 0.6)
    for label, over in variants:
        over = dict(over, DAILY_LOSS_TARGET_USD=tgt)
        saved = {k: getattr(config, k, None) for k in over}
        for k, v in over.items():
            setattr(config, k, v)
        try:
            tr = sequential_trades(ctx, df)
        finally:
            for k, v in saved.items():
                setattr(config, k, v)
        net, paths, ntr = {}, {}, {}
        worst = 0.0
        for t in tr:
            d = int(ctx.day[t["i"]])
            net[d] = net.get(d, 0.0) + t["pnl"]
            paths.setdefault(d, []).append(net[d])
            ntr[d] = ntr.get(d, 0) + 1
        for d in all_days:
            paths.setdefault(d, [])
            worst = min(worst, net.get(d, 0.0))
        ok = lambda ds: sum(1 for d in ds if net.get(d, 0.0) <= -tgt + 0.5) / max(len(ds), 1)
        n_ok = sum(1 for d in all_days if net.get(d, 0.0) <= -tgt + 0.5)
        lo, hi = wilson(n_ok, len(all_days))
        unres = sum(1 for t in tr if t["result"] == "CHIUSURA")
        slips = sum(1 for t in tr if t.get("slip"))
        big = sum(1 for t in tr if t["sl_usd"] > config.SL_USD + 0.5)
        mean_net = sum(net.values()) / max(len(all_days), 1)
        burn, med = _challenge_sim([paths[d] for d in all_days])
        print(f"   {label:38s} giorni a {core.fmt_usd(-tgt, True)}: {ok(all_days)*100:3.0f}% (IC95 {lo*100:.0f}-{hi*100:.0f}; vecchi {ok(all_days[:cut])*100:.0f}%, recenti {ok(all_days[cut:])*100:.0f}%) | "
              f"trade/g {sum(ntr.values())/max(len(all_days),1):.1f} (con SL adattato {big}) | non risolti {unres} | oltre avviso {slips} | "
              f"saldo medio/g {core.fmt_usd(mean_net, True)} | peggior giorno {core.fmt_usd(worst, True)} | "
              f"CHALLENGE: bruciato {burn*100:.0f}% in ~{med} giorni")
    print("   Il saldo medio vicino a zero e' normale (nessun vantaggio direzionale): conta la velocita' con cui si arriva a -10.000.")
    print("   'peggior giorno' deve restare sopra il limite giornaliero; i salti oltre lo stop sul broker non sono simulabili con candele M5.")


def grid_sl_tp(ctx, df):
    """SL piu' vicino / TP piu' lontano: quanti giorni raggiungono l'obiettivo in dollari e quanto costano i TP."""
    tgt = 2000.0
    combos = [(2000, 2000, 3), (2000, 2500, 3), (2000, 3000, 3), (2000, 4000, 3),
              (1500, 2000, 4), (1500, 3000, 4), (1000, 2000, 6), (1000, 3000, 6)]
    print(f"\n=== SL PIU' VICINO / TP PIU' LONTANO (obiettivo {tgt:.0f}$ al giorno come somma degli SL, partenza subito) ===")
    print("   SL$ / TP$ / max segnali | giorni con obiettivo | trade/giorno | TP totali | giorni chiusi con il virtuale in GUADAGNO | "
          "P&L virtuale | P&L reale | non risolti alle 21:45")
    for sl, tp, mx in combos:
        over = dict(SL_USD=float(sl), SL_POINTS=sl / config.USD_PER_POINT, TP_USD=float(tp), TP_POINTS=tp / config.USD_PER_POINT,
                    DAILY_LOSS_TARGET_USD=tgt, BASE_RELAX_LEVEL=2, MAX_SIGNALS_PER_DAY=mx, TARGET_SIGNALS_PER_DAY=mx,
                    STOP_AFTER_EXECUTION=False, MIN_COMPLETION_SL_USD=300.0)
        saved = {k: getattr(config, k) for k in over}
        for k, v in over.items():
            setattr(config, k, v)
        try:
            tr = sequential_trades(ctx, df)
        finally:
            for k, v in saved.items():
                setattr(config, k, v)
        d = daily_view(ctx, tr)
        loss, net = {}, {}
        for t in tr:
            dd = int(ctx.day[t["i"]])
            net[dd] = net.get(dd, 0.0) + t["pnl"]
            if t["result"] == "SL":
                loss[dd] = loss.get(dd, 0.0) + t["sl_usd"]
        ok = sum(1 for v in loss.values() if v >= tgt - 0.5)
        lo, hi = wilson(ok, d["days"])
        n_tp = sum(1 for t in tr if t["result"] == "TP")
        n_close = sum(1 for t in tr if t["result"] == "CHIUSURA")
        gain_days = sum(1 for v in net.values() if v > 0)
        pnl = sum(t["pnl"] for t in tr)
        theo = tp / (tp + sl) * 100
        print(f"   SL {sl} / TP {tp} / max {mx} (a caso {theo:.0f}% per trade): {ok}/{d['days']} giorni ({ok/max(d['days'],1)*100:.0f}%, IC95 {lo*100:.0f}-{hi*100:.0f}) | "
              f"{d['avg_sig']:.1f} | TP {n_tp} | {gain_days} | {core.fmt_usd(pnl, True)} | "
              f"{core.fmt_usd(-pnl * config.MIRROR_LOT_RATIO, True)} | {n_close}")
    print("   Attenzione: un TP piu' lontano alza la probabilita' dello SL ma, quando viene toccato, il virtuale guadagna di piu' "
          "e il reale perde di piu'. Senza vantaggio direzionale il P&L atteso resta vicino a zero: cambia solo come e' distribuito.")


SEQ_VARIANTS = [
    ("CONFIG ATTUALE (come in config.py)", dict(DAILY_LOSS_TARGET_USD=getattr(config, "DAILY_LOSS_TARGET_USD", 0.0))),
    ("OBIETTIVO 2.500$: SL 2.200$ + completamento 300$, partenza subito, fino a 4 segnali, ultimo 16:00",
     dict(DAILY_LOSS_TARGET_USD=2500.0, STOP_AFTER_EXECUTION=False, BASE_RELAX_LEVEL=2, TARGET_SIGNALS_PER_DAY=4, MAX_SIGNALS_PER_DAY=4, MIN_SIGNAL_GAP_MIN=10, LAST_SIGNAL_TIME=time(16, 0))),
    ("OBIETTIVO 2.500$: come sopra, ultimo segnale 15:00",
     dict(DAILY_LOSS_TARGET_USD=2500.0, STOP_AFTER_EXECUTION=False, BASE_RELAX_LEVEL=2, TARGET_SIGNALS_PER_DAY=4, MAX_SIGNALS_PER_DAY=4, MIN_SIGNAL_GAP_MIN=10)),
    ("OBIETTIVO 2.500$ con UN SOLO SL da 2.500$ (margine sullo slippage di soli 0,96 pt), fino a 2 segnali",
     dict(DAILY_LOSS_TARGET_USD=2500.0, SL_USD=2500.0, SL_POINTS=2500.0 / (1.04 * 100), STOP_AFTER_EXECUTION=False, BASE_RELAX_LEVEL=2, TARGET_SIGNALS_PER_DAY=2, MAX_SIGNALS_PER_DAY=2, MIN_SIGNAL_GAP_MIN=10)),
    ("config attuale (filtri selettivi, ultimo segnale 15:00)", {}),
    ("filtri allargati (base 1)", dict(BASE_RELAX_LEVEL=1)),
    ("PARTENZA SUBITO: 2 tentativi, direzione dal trend (EMA+VWAP) appena si apre la finestra", dict(BASE_RELAX_LEVEL=2, TARGET_SIGNALS_PER_DAY=2, MAX_SIGNALS_PER_DAY=2, MIN_SIGNAL_GAP_MIN=10)),
    ("PARTENZA SUBITO: 3 tentativi, direzione dal trend (EMA+VWAP)", dict(BASE_RELAX_LEVEL=2, TARGET_SIGNALS_PER_DAY=3, MAX_SIGNALS_PER_DAY=3, MIN_SIGNAL_GAP_MIN=10)),
    ("PARTENZA SUBITO: 2 tentativi, ultimo segnale 16:00", dict(BASE_RELAX_LEVEL=2, TARGET_SIGNALS_PER_DAY=2, MAX_SIGNALS_PER_DAY=2, MIN_SIGNAL_GAP_MIN=10, LAST_SIGNAL_TIME=time(16, 0))),
    ("ultimo segnale alle 14:00", dict(LAST_SIGNAL_TIME=time(14, 0))),
    ("ultimo segnale alle 16:00", dict(LAST_SIGNAL_TIME=time(16, 0))),
    ("ultimo segnale alle 20:00 (nessun limite)", dict(LAST_SIGNAL_TIME=time(20, 0))),
    ("WHAT-IF: 2 tentativi (il secondo solo dopo un TP)", dict(STOP_AFTER_EXECUTION=False, MAX_SIGNALS_PER_DAY=2)),
    ("WHAT-IF: 3 tentativi (il successivo solo dopo un TP)", dict(STOP_AFTER_EXECUTION=False, MAX_SIGNALS_PER_DAY=3)),
    ("WHAT-IF: 2 tentativi, filtri allargati, distanza 10'", dict(STOP_AFTER_EXECUTION=False, MAX_SIGNALS_PER_DAY=2, BASE_RELAX_LEVEL=1, TARGET_SIGNALS_PER_DAY=2, MIN_SIGNAL_GAP_MIN=10)),
    ("WHAT-IF: 3 tentativi, filtri allargati, distanza 10'", dict(STOP_AFTER_EXECUTION=False, MAX_SIGNALS_PER_DAY=3, BASE_RELAX_LEVEL=1, TARGET_SIGNALS_PER_DAY=3, MIN_SIGNAL_GAP_MIN=10)),
]


# ---------- varianti operative ----------
def max_open(trades):
    ev = sorted([(t["i"], 1) for t in trades] + [(t["exit_i"], -1) for t in trades])
    cur = best = 0
    for _, delta in ev:
        cur += delta
        best = max(best, cur)
    return best


def run_variant(ctx, df, label, overrides, opposite=False):
    """Cambia solo parametri di ESECUZIONE (non gli indicatori) e rilegge il risultato giornaliero."""
    saved = {k: getattr(config, k) for k in overrides}
    for k, v in overrides.items():
        setattr(config, k, v)
    try:
        sg, _ = paced_signals(ctx, df)
        if opposite:  # per ogni segnale apre anche la direzione opposta nello stesso istante
            sg = sg + [(ts, core.opposite(loser), price) for ts, loser, price in sg]
        tr = simulate(ctx, sg, overlap=True, max_per_day=0 if opposite else None)
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
    d, sm = daily_view(ctx, tr), summarize(tr)
    print(f"   {label}: SL in {d['hit']}/{d['days']} giorni ({d['rate']*100:.0f}%, IC95 {d['ci'][0]*100:.0f}-{d['ci'][1]*100:.0f}) | "
          f"{d['avg_sig']:.1f} trade/giorno | max aperti insieme {max_open(tr)} | TP/giorno {sm['TP']/max(d['days'],1):.1f} | "
          f"P&L speculare reale {core.fmt_usd(d['real'], True)}")


VARIANTS = [
    ("attuale (base 0, target 4, tetto 8, distanza 20')", {}, False),
    ("piu' tentativi (base 1, 8, 20, 10')", dict(BASE_RELAX_LEVEL=1, TARGET_SIGNALS_PER_DAY=8, MAX_SIGNALS_PER_DAY=20, MIN_SIGNAL_GAP_MIN=10), False),
    ("distanziati 60' (base 1, 4, 8)", dict(BASE_RELAX_LEVEL=1, MIN_SIGNAL_GAP_MIN=60), False),
    ("distanziati 120' (base 1, 4, 6)", dict(BASE_RELAX_LEVEL=1, MAX_SIGNALS_PER_DAY=6, MIN_SIGNAL_GAP_MIN=120), False),
    ("coppie opposte (come attuale, ogni segnale + il contrario)", {}, True),
]


# ---------- ottimizzazione ----------
COMPARE = {
    "trend-pullback": {"mode": "trend", "trigger": "pullback"},
    "trend-breakout": {"mode": "trend", "trigger": "breakout"},
    "range-VWAP": {"mode": "reversion"},
    "adattiva-pullback": {"mode": "adaptive", "trigger": "pullback"},
    "adattiva-breakout": {"mode": "adaptive", "trigger": "breakout"},
}

GRID = {
    "trigger": ["pullback", "breakout"],
    "er_trend_min": [0.20, 0.30],
    "er_range_max": [0.08, 0.12, 0.16],
    "vwap_dev_k": [1.5, 2.0, 2.5],
    "body_atr_min": [0.4, 0.6],
    "atr_min": [2.5, 3.5],
}


def optimize(df, ctx, mode="adaptive"):
    split = int(ctx.n * 0.7)
    keys = list(GRID)
    results = []
    tested = 0
    for combo in itertools.product(*GRID.values()):
        params = dict(zip(keys, combo))
        params["mode"] = mode
        tested += 1
        sigs = [s for s in strategy_hedge.run(df, params) if ctx.pos[s[0]] < split]
        s = summarize(simulate(ctx, sigs))
        if s["decided"] >= MIN_TRADES_TRAIN:
            results.append((s["ci"][0], params, s))
    if not results:
        print("Nessuna combinazione con abbastanza trade in addestramento: servono piu' dati (--pages).")
        return None
    results.sort(key=lambda r: r[0], reverse=True)
    print(f"\n{tested} combinazioni provate: piu' se ne provano, piu' il migliore e' frutto del caso.")
    print(f"Migliori 5 in addestramento (primo 70% dei dati, ordinati per limite inferiore IC95):")
    for _, params, s in results[:5]:
        print(" ", params)
        print("   ", line("train", s))

    best = results[0][1]
    test_sigs = [s for s in strategy_hedge.run(df, best) if ctx.pos[s[0]] >= split]
    test_trades = simulate(ctx, test_sigs)
    test = summarize(test_trades)
    base_test = summarize(baseline(ctx, start_i=split))
    print("\n=== VERIFICA FUORI CAMPIONE (ultimo 30%, mai visto in ottimizzazione) ===")
    print("Parametri scelti:", best)
    print(line("strategia", test))
    print(line("ingresso cieco", base_test))
    return best, test, base_test


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=4, help="pagine da 5000 candele M5 (circa 17 giorni di mercato l'una)")
    ap.add_argument("--csv", type=str, help="CSV con datetime,open,high,low,close (UTC) al posto di Twelve Data")
    ap.add_argument("--optimize", action="store_true")
    ap.add_argument("--mode", default="adaptive", choices=["adaptive", "trend", "reversion"],
                    help="modalita' da ottimizzare con --optimize")
    args = ap.parse_args()

    df = clean(pd.read_csv(args.csv)) if args.csv else fetch_history(args.pages)
    ctx = Ctx(df)
    print(f"\nDati: {len(df)} candele M5 dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(f"Parametri: SL {config.SL_USD:.0f}$ ({config.SL_POINTS:.2f} pt) | TP {config.TP_USD:.0f}$ "
          f"({config.TP_POINTS:.2f} pt) | slippage max {config.SLIPPAGE_MAX_USD:.0f}$ | "
          f"finestra {config.SIGNAL_START:%H:%M}-{config.SIGNAL_END:%H:%M} | chiusura {config.FORCE_CLOSE:%H:%M}")

    has_vol = "volume" in df.columns and df["volume"].fillna(0).nunique() > 1
    print(f"Volumi nel feed: {'si (VWAP ponderato)' if has_vol else 'no (VWAP = media di prezzo di sessione)'}")

    print("\n=== CONFRONTO MODALITA' (parametri di default, tutti i dati) ===")
    for name, over in COMPARE.items():
        tr = simulate(ctx, strategy_hedge.run(df, over))
        print(line(name, summarize(tr)))
        print("   ", daily_line("obiettivo giornaliero", daily_view(ctx, tr)))
    print(line("ingresso cieco", summarize(baseline(ctx))))

    print("\n=== OBIETTIVO GIORNALIERO E TENTATIVI (le righe senza 'OBIETTIVO' contano solo 'almeno uno SL', come nei report precedenti) ===")
    for label, over in SEQ_VARIANTS:
        run_sequential(ctx, df, label, over)
    run_sequential(ctx, df, "riferimento cieco (direzione a caso)", dict(), blind=True)

    print("\n=== SENSIBILITA' ALLO SL (un trade al giorno, TP e resto invariati): cosa cambia se lo SL e' piu' vicino ===")
    for sl in (2200, 2000, 1800, 1500):
        pts = sl / config.USD_PER_POINT
        theo = config.TP_POINTS / (config.TP_POINTS + pts) * 100
        run_sequential(ctx, df, f"SL {sl}$ ({pts:.2f} pt, teorico a caso {theo:.1f}%, margine su slippage {(config.SLIPPAGE_POINTS - pts):.2f} pt)",
                       dict(SL_USD=float(sl), SL_POINTS=pts))

    grid_sl_tp(ctx, df)
    net_target_report(ctx, df)
    optimize_report(ctx, df)

    print("\n=== CONFRONTO EMA (un trade al giorno, resto come config attuale) ===")
    for name, emas in (("EMA 10/20/100", (10, 20, 100)), ("EMA 9/20/200 (attuale)", (9, 20, 200))):
        prm = {"ema_fast": emas[0], "ema_mid": emas[1], "ema_trend": emas[2]}
        _t = getattr(config, "DAILY_LOSS_TARGET_USD", 0.0)
        config.DAILY_LOSS_TARGET_USD = 0.0
        try:
            tr = sequential_trades(ctx, df, params=prm)
        finally:
            config.DAILY_LOSS_TARGET_USD = _t
        d, sm = daily_view(ctx, tr), summarize(tr)
        first_sl = sum(1 for t in tr if t["n"] == 1 and t["result"] == "SL")
        print(f"   {name}: SL in {d['hit']}/{d['days']} giorni ({d['rate']*100:.0f}%, IC95 {d['ci'][0]*100:.0f}-{d['ci'][1]*100:.0f}) | "
              f"{d['avg_sig']:.1f} trade/giorno | SL-first sui trade {sm['SL']}/{max(len(tr),1)} | TP/giorno {sm['TP']/max(d['days'],1):.1f}")
        tr_all = simulate(ctx, strategy_hedge.run(df, prm))
        print("     ", line("tutti i segnali del livello selettivo", summarize(tr_all)))
    print("   Poche giornate: differenze di pochi punti sono rumore. Se i segnali non battono il riferimento cieco, il vantaggio e' solo il numero di tentativi.")
    print("Soglia teorica ingresso cieco: "
          f"{config.TP_POINTS / (config.TP_POINTS + config.SL_POINTS) * 100:.1f}% SL-first")

    if args.optimize:
        optimize(df, ctx, args.mode)
    print("\nNota: il risultato in campione e' ottimistico. Vale solo la verifica fuori campione, "
          "e solo se l'intervallo di confidenza sta chiaramente sopra l'ingresso cieco.")


if __name__ == "__main__":
    main()
