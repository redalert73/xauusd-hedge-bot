# ==========================================
# NUCLEO COMUNE LIVE + BACKTEST
# ==========================================
# Livelli, orari ed esito dei trade vivono qui, cosi' il bot live e il
# backtest usano esattamente le stesse regole.

import pandas as pd

import config

CANDLE_MIN = 5


# ---------- tempo ----------
def to_rome(ts_utc_naive):
    """Timestamp UTC (naive, come li restituisce Twelve Data con timezone=UTC) -> ora italiana."""
    return pd.Timestamp(ts_utc_naive).tz_localize("UTC").tz_convert(config.TIMEZONE)


def candle_end_rome(candle_start_utc_naive):
    return to_rome(candle_start_utc_naive) + pd.Timedelta(minutes=CANDLE_MIN)


def in_signal_window(dt_rome):
    t = dt_rome.time()
    return config.SIGNAL_START <= t < config.SIGNAL_END


def signal_allowed(candle_end_rome):
    """Finestra segnali (06:00-20:00) E prima di LAST_SIGNAL_TIME (la candela deve chiudere entro quell'ora)."""
    last = getattr(config, "LAST_SIGNAL_TIME", None)
    if last is not None and candle_end_rome.time() > last:
        return False
    return in_signal_window(candle_end_rome)


def at_or_past_force_close(dt_rome):
    return dt_rome.time() >= config.FORCE_CLOSE


# ---------- ritmo dei segnali ----------
def minutes_of(t):
    return t.hour * 60 + t.minute


def max_relax_level(signals_today, end_minutes):
    """Quanto possono essere allentati i filtri, in base al ritmo dei segnali.

    0 = strategia selettiva | 1 = filtri allargati | 2 = "quota" (solo trend EMA10/20 + VWAP).
    Il bot prova sempre prima il livello 0, poi 1, poi 2 fino al massimo consentito qui.
    end_minutes = minuti dalla mezzanotte italiana a cui CHIUDE la candela del segnale.
    """
    base = config.BASE_RELAX_LEVEL
    target = config.TARGET_SIGNALS_PER_DAY
    if not target or signals_today >= target:
        return base
    start, end = minutes_of(config.SIGNAL_START), minutes_of(config.SIGNAL_END)
    frac = min(max((end_minutes - start) / (end - start), 0.0), 1.0)
    behind = target * min(frac / config.PACE_DEADLINE_FRAC, 1.0) - signals_today
    if frac >= config.QUOTA_FRAC or behind >= 1.5:
        return 2
    if behind >= 0.5:
        return max(base, 1)
    return base


def gap_ok(minutes_since_last):
    return minutes_since_last is None or minutes_since_last >= config.MIN_SIGNAL_GAP_MIN


# ---------- direzioni e livelli ----------
def opposite(direction):
    return "SELL" if direction == "BUY" else "BUY"


def sl_points(sl_usd=None):
    return (sl_usd if sl_usd else config.SL_USD) / config.USD_PER_POINT


def target_mode():
    """'netto' = l'obiettivo e' il saldo del giorno (TP compresi); 'lordo' = somma dei soli SL toccati."""
    return getattr(config, "DAILY_TARGET_MODE", "netto")


def daily_target(stats):
    """Obiettivo del giorno (in $). 2.000$ con il primo trade; se il primo trade non ha chiuso la giornata
    (es. un TP), l'obiettivo sale a 2.200$ per i trade successivi. Solo modalita' netta."""
    base = getattr(config, "DAILY_LOSS_TARGET_USD", 0)
    multi = getattr(config, "DAILY_LOSS_TARGET_MULTI_USD", base)
    done = sum(stats.get(k, 0) for k in ("SL", "TP", "AMBIGUO", "CHIUSURA"))
    net = stats.get("pnl_usd", 0.0)
    if base and target_mode() == "netto" and done >= 1 and net > -base + 0.5:
        return multi
    return base


def next_sl_usd(loss_today, net_today=None, target=None):
    """SL (in $) del prossimo segnale. None = obiettivo giornaliero gia' raggiunto.
    Modalita' netta: lo SL e' quanto serve per chiudere il giorno a -obiettivo, contando i TP gia' presi
    (es. dopo un TP da +2.000 il prossimo SL e' 4.000), con un tetto MAX_SL_USD."""
    if target is None:
        target = getattr(config, "DAILY_LOSS_TARGET_USD", 0)
    if not target:
        return config.SL_USD
    if target_mode() == "netto" and net_today is not None:
        remaining = target + net_today
        if remaining <= 0.5:
            return None
        # SL = quanto serve per arrivare a -obiettivo, limitato tra MIN_SL_USD (2.000$) e MAX_SL_USD (2.200$).
        # Con saldo sotto zero il minimo fa chiudere la giornata oltre l'obiettivo, mai sotto il minimo.
        lo = getattr(config, "MIN_SL_USD", 2000.0)
        hi = getattr(config, "MAX_SL_USD", 2200.0)
        return min(max(remaining, lo), hi)
    remaining = target - loss_today
    if remaining <= 0.5:
        return None
    if remaining >= config.SL_USD:
        return config.SL_USD
    return max(remaining, getattr(config, "MIN_COMPLETION_SL_USD", 300.0))


def slip_usd_for(net_today=0.0):
    """Perdita del singolo trade a cui scatta l'avviso: il saldo del giorno non deve scendere sotto -SLIPPAGE_MAX_USD."""
    if target_mode() == "netto" and getattr(config, "DAILY_LOSS_TARGET_USD", 0):
        return config.SLIPPAGE_MAX_USD + (net_today or 0.0)
    return config.SLIPPAGE_MAX_USD


def levels(entry, loser_dir, sl_usd=None, slip_usd=None):
    """Livelli di prezzo per la gamba PERDENTE e per quella SPECULARE."""
    sgn = 1 if loser_dir == "BUY" else -1
    loser = {
        "dir": loser_dir,
        "entry": entry,
        "sl": entry - sgn * sl_points(sl_usd),        # obiettivo
        "tp": entry + sgn * config.TP_POINTS,        # da evitare
        "slip": entry - sgn * ((slip_usd or config.SLIPPAGE_MAX_USD) / config.USD_PER_POINT),  # limite da non raggiungere
    }
    mirror = {
        "dir": opposite(loser_dir),
        "entry": entry,
        "tp": loser["sl"],   # il TP dello speculare coincide con lo SL del perdente
        "sl": loser["tp"],   # lo SL dello speculare coincide con il TP del perdente
    }
    return loser, mirror


# ---------- esito di una candela ----------
def step_outcome(loser_dir, entry, high, low, sl_usd=None, slip_usd=None):
    """Valuta una candela CHIUSA per la gamba perdente.

    Ritorna (esito, slip_breach, adverse_usd) con esito in
    None | "SL" | "TP" | "AMBIGUO" (SL e TP toccati nella stessa candela:
    l'ordine reale non e' ricostruibile da dati M5).
    slip_breach = True se la candela ha percorso oltre il limite slippage.
    """
    if loser_dir == "BUY":
        adverse = entry - low
        favorable = high - entry
    else:
        adverse = high - entry
        favorable = entry - low
    adverse = max(adverse, 0.0)
    hit_sl = adverse >= sl_points(sl_usd)
    hit_tp = favorable >= config.TP_POINTS
    slip = adverse >= ((slip_usd or config.SLIPPAGE_MAX_USD) / config.USD_PER_POINT)
    adverse_usd = adverse * config.USD_PER_POINT
    if hit_sl and hit_tp:
        return "AMBIGUO", slip, adverse_usd
    if hit_sl:
        return "SL", slip, adverse_usd
    if hit_tp:
        return "TP", slip, adverse_usd
    return None, slip, adverse_usd


def pnl_usd(loser_dir, entry, exit_price):
    sgn = 1 if loser_dir == "BUY" else -1
    return (exit_price - entry) * sgn * config.USD_PER_POINT


# ---------- formattazione ----------
def fmt_usd(x, sign=False):
    s = f"{abs(x):,.0f}".replace(",", ".")
    if sign:
        return f"{'+' if x >= 0 else '-'}{s}$"
    return f"{s}$"
