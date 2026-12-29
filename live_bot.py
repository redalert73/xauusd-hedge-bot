# ==========================================
# LIVE BOT - HEDGE XAU/USD (un ciclo per esecuzione)
# ==========================================
# Pensato per GitHub Actions ogni 5 minuti. Ogni esecuzione:
#   1. scarica le candele M5 da Twelve Data (scarta quella ancora in corso)
#   2. aggiorna TUTTI i segnali ancora aperti (SL / TP / slippage / chiusura 21:45)
#   3. cerca un nuovo segnale (solo 06:00-20:00 ora italiana)
#   4. legge i comandi Telegram (/stato /stop /riprendi /fatto)
#
# Con SINGLE_POSITION (default) c'e' una sola posizione alla volta: nessun nuovo segnale
# finche' quello aperto non si chiude, e dopo uno SL niente altri segnali per quel giorno.
# Con SINGLE_POSITION = False i segnali sono indipendenti (piu' posizioni insieme).
#
# Log volutamente scarni: nei repo pubblici i log di Actions sono leggibili.

import json
import os
from pathlib import Path

import pandas as pd
import requests

import config
import hedge_core as core
import news
import notifier
from strategies import strategy_hedge

STATE_FILE = Path(__file__).resolve().parent / "state" / "xauusd_state.json"
SCHEMA = 3
TD_URL = "https://api.twelvedata.com/time_series"


# ---------- stato ----------
def op_was_late(op):
    """True se /eseguito e' arrivato oltre LATE_EXEC_MIN minuti dalla chiusura della candela del segnale."""
    try:
        conf = pd.Timestamp(op["confirmed_at"])
        end = core.candle_end_rome(pd.Timestamp(op["candle_start"]))
        if conf.tzinfo is None:
            conf = conf.tz_localize(config.TIMEZONE)
        if end.tzinfo is None:
            end = end.tz_localize(config.TIMEZONE)
        return (conf - end).total_seconds() / 60 > LATE_EXEC_MIN
    except (KeyError, TypeError, ValueError):
        return False


LATE_EXEC_MIN = 15
PRICE_MAX_DIST = 3   # /prezzo entro 3 punti dal segnale: confermo; oltre non confermo


def new_state(day):
    return {
        "schema": SCHEMA,
        "day": day,
        "signals_today": 0,
        "tp_streak": 0,            # TP presi di fila oggi (uno SL o un'esecuzione anomala azzera il conteggio)
        "paused": False,
        "done_today": False,       # /fatto: hai gia' toccato lo SL, niente altri segnali oggi
        "positions": [],           # segnali ancora aperti
        "loss_today": 0.0,         # somma degli SL toccati oggi (obiettivo giornaliero in $)
        "last_signal_candle": None,
        "tg_offset": 0,
        "summary_sent": False,
        "news": None,              # calendario notizie scaricato (resta anche nei giorni successivi)
        "news_day_sent": False,    # elenco notizie di oggi gia' inviato
        "news_alerted": [],        # notizie per cui ho gia' avvisato con posizione aperta
        "news_ok": True,           # calendario disponibile
        "stats": {"SL": 0, "TP": 0, "AMBIGUO": 0, "CHIUSURA": 0, "pnl_usd": 0.0, "slip_alerts": 0},
    }


def load_state(day):
    if not STATE_FILE.exists():
        # file assente: cache scaduta oppure primo avvio. Stesso trattamento dello stato illeggibile
        lost = new_state(day)
        lost["state_lost"] = True
        return lost
    try:
        st = json.loads(STATE_FILE.read_text())
        if st.get("schema") != SCHEMA:
            raise ValueError("schema vecchio")
    except Exception:
        # stato illeggibile: posizioni e contatori persi. Blocco i nuovi segnali finche' non scrivi /stato-ok
        lost = new_state(day)
        lost["state_lost"] = True
        return lost
    if st["day"] != day:  # nuovo giorno: azzero i contatori, tengo offset Telegram e posizioni non chiuse
        fresh = new_state(day)
        fresh["tg_offset"] = st.get("tg_offset", 0)
        fresh["positions"] = st.get("positions", [])
        fresh["news"] = st.get("news")
        fresh["state_lost"] = st.get("state_lost", False)
        fresh["state_lost_alerted"] = st.get("state_lost_alerted", False)
        return fresh
    return st


def save_state(st):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, indent=2))


# ---------- dati ----------
def download_candles(now_utc=None):
    api_key = os.getenv("TWELVE_DATA_API_KEY")
    if not api_key:
        print("TWELVE_DATA_API_KEY mancante.")
        return None
    try:
        r = requests.get(
            TD_URL,
            params={
                "symbol": config.SYMBOL, "interval": config.TIMEFRAME,
                "outputsize": config.CANDLES_TO_FETCH, "timezone": "UTC",
                "order": "ASC", "apikey": api_key,
            },
            timeout=15,
        )
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        print(f"Errore Twelve Data: {type(e).__name__}")
        return None
    if data.get("status") == "error" or "values" not in data:
        print(f"Twelve Data: {data.get('code')} {str(data.get('message'))[:150]}")
        return None

    df = pd.DataFrame(data["values"])
    df["datetime"] = pd.to_datetime(df["datetime"])
    df = df.set_index("datetime").sort_index()
    for col in ("open", "high", "low", "close", "volume"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])

    # scarto la candela ancora in corso (il suo segnale potrebbe sparire a chiusura)
    now_utc = now_utc if now_utc is not None else pd.Timestamp.now(tz="UTC").tz_localize(None)
    if len(df) and df.index[-1] + pd.Timedelta(minutes=core.CANDLE_MIN) > now_utc:
        df = df.iloc[:-1]
    return df if len(df) else None


# ---------- messaggi ----------
def p2(x):
    return f"{x:,.2f}"


def signal_message(sig, loser, mirror, when_rome, sl_usd=None, loss_today=0.0, net_today=0.0, slip_usd=None):
    sl_usd = sl_usd or config.SL_USD
    slip_usd = slip_usd or config.SLIPPAGE_MAX_USD
    if sl_usd < config.SL_USD - 0.5:
        sl_tag = "DI COMPLETAMENTO"
    elif sl_usd > config.SL_USD + 0.5:
        sl_tag = "ADATTATO (recupera i TP di oggi)"
    else:
        sl_tag = "obiettivo"
    if not config.DAILY_LOSS_TARGET_USD:
        goal = ""
    elif core.target_mode() == "netto":
        goal = (f"Saldo di oggi sul virtuale: {core.fmt_usd(net_today, True)} | obiettivo {core.fmt_usd(-config.DAILY_LOSS_TARGET_USD, True)}"
                f" | limite giornaliero {core.fmt_usd(-config.SLIPPAGE_MAX_USD, True)}\n\n")
    else:
        goal = f"Obiettivo giornaliero: {core.fmt_usd(loss_today)} fatti su {core.fmt_usd(config.DAILY_LOSS_TARGET_USD)}\n\n"
    sl_pts = core.sl_points(sl_usd)
    level = sig.get("relax", 0)
    note = {
        0: "Filtri: selettivi",
        1: "Filtri: allargati (ritmo segnali sotto target)",
        2: "Filtri: minimi, segnale di QUOTA (serve a mantenere il ritmo, nessun vantaggio statistico)",
    }[level]
    return (
        "SEGNALE HEDGE XAU/USD\n"
        f"Candela chiusa alle {when_rome:%H:%M} (ora IT) | ATR {sig['atr']:.1f} | RSI {sig['rsi']:.0f}\n"
        f"Regime {sig.get('regime', '-')} | ER {sig.get('er', float('nan')):.2f} | "
        f"VWAP sessione {sig.get('vwap', float('nan')):,.2f}\n"
        f"{note}\n\n"
        f"BROKER PERDENTE: {loser['dir']} {config.LOT_SIZE} @ {p2(loser['entry'])} (conto virtuale)\n"
        f"  SL {sl_tag} {p2(loser['sl'])}  ({core.fmt_usd(-sl_usd, True)})\n"
        f"  TP da evitare {p2(loser['tp'])}  ({core.fmt_usd(config.TP_USD, True)})\n"
        f"  Limite slippage {p2(loser['slip'])}  ({core.fmt_usd(-slip_usd, True)}) MAI da raggiungere\n\n"
        f"BROKER SPECULARE (reale): {mirror['dir']} {config.MIRROR_LOT} @ {p2(mirror['entry'])}\n"
        f"  TP {p2(mirror['tp'])}  ({core.fmt_usd(sl_usd * config.MIRROR_LOT_RATIO, True)})\n"
        f"  SL {p2(mirror['sl'])}  ({core.fmt_usd(-config.TP_USD * config.MIRROR_LOT_RATIO, True)})\n\n"
        f"Distanze dal tuo prezzo di ingresso: SL {sl_pts:.2f} pt | TP {config.TP_POINTS:.2f} pt | "
        f"slippage {slip_usd / config.USD_PER_POINT:.2f} pt\n"
        f"(i livelli sopra partono dalla chiusura della candela: se entri a un prezzo diverso, applica le stesse distanze)\n\n"
        + goal
        + f"Chiusura automatica: {config.FORCE_CLOSE:%H:%M} | Segnale n. {{n}} di oggi"
        + ("\nPosizione unica: non ne apro altre finche' non ti scrivo l'esito." if config.SINGLE_POSITION else "")
        + (f"\nSe lo apri, premi Eseguito (o scrivi /eseguito) entro {config.CONFIRM_TIMEOUT_MIN} minuti: solo allora lo seguo." if config.REQUIRE_CONFIRMATION else "")
        + (f"\nEntra solo se il prezzo e' ancora entro 3 punti dal segnale: altrimenti premi Non eseguito." if config.REQUIRE_CONFIRMATION else "")
        + ("\nDOPO L'APERTURA scrivi /prezzo <prezzo reale>, es. /prezzo 4402.15: ricalcolo SL e TP esatti." if config.REQUIRE_CONFIRMATION else "")
    )


# ---------- aggiornamento dei segnali aperti ----------
def manage_positions(st, df, now_rome):
    stats = st["stats"]
    r = config.MIRROR_LOT_RATIO
    remaining = []

    for op in st["positions"]:
        start = pd.Timestamp(op["candle_start"])
        label = f"{core.candle_end_rome(start):%H:%M}"
        sl_usd = op.get("sl_usd") or config.SL_USD
        slip_usd = op.get("slip_usd") or config.SLIPPAGE_MAX_USD
        loser, _ = core.levels(op["entry"], op["loser"], sl_usd, slip_usd)
        resolved = False

        if not op.get("confirmed", True):
            age_min = (now_rome - core.candle_end_rome(start)).total_seconds() / 60
            if age_min > config.CONFIRM_TIMEOUT_MIN or core.at_or_past_force_close(now_rome):
                st["signals_today"] = max(0, st["signals_today"] - 1)
                notifier.send_notification(
                    f"Segnale delle {label} scaduto: non confermato con /eseguito. NON aprirlo: non conta."
                )
            else:
                remind = getattr(config, "CONFIRM_REMINDER_MIN", 5)
                if remind and age_min >= remind and not op.get("reminded"):
                    op["reminded"] = True
                    left = max(1, int(config.CONFIRM_TIMEOUT_MIN - age_min))
                    now_px = float(df["close"].iloc[-1])
                    mirror_dir = "BUY" if op["loser"] == "SELL" else "SELL"
                    notifier.send_notification(
                        f"PROMEMORIA: segnale delle {label} ancora da confermare.\n"
                        f"PERDENTE {op['loser']} {config.LOT_SIZE} | SPECULARE {mirror_dir} {config.MIRROR_LOT}\n"
                        f"Prezzo del segnale {p2(op['entry'])} | ultimo prezzo {p2(now_px)}\n"
                        f"Se entri ora, SL a {core.sl_points(sl_usd):.2f} pt dal TUO prezzo di ingresso.\n"
                        f"Restano circa {left} minuti: se lo apri, premi Eseguito, poi scrivi /prezzo <prezzo reale>."
                    )
                remind2 = getattr(config, "CONFIRM_REMINDER2_MIN", 0)
                if remind2 and age_min >= remind2 and not op.get("reminded2"):
                    op["reminded2"] = True
                    left = max(1, int(config.CONFIRM_TIMEOUT_MIN - age_min))
                    notifier.send_notification(
                        f"ULTIMO PROMEMORIA: segnale delle {label} non confermato.\n"
                        f"Mancano circa {left} minuti. Se lo hai aperto: premi Eseguito, poi scrivi /prezzo <prezzo reale>.\n"
                        "Se non lo apri, non fare nulla: scade da solo."
                    )
                remaining.append(op)
            continue

        if op.get("confirmed_at") and not op.get("price_set") and not op.get("price_reminded"):
            since = (now_rome - pd.Timestamp(op["confirmed_at"])).total_seconds() / 60
            prem = getattr(config, "PRICE_REMINDER_MIN", 0)
            if prem and since >= prem:
                op["price_reminded"] = True
                notifier.send_notification(
                    f"MANCA IL PREZZO REALE del segnale delle {label}.\n"
                    "Scrivi /prezzo <prezzo a cui sei entrato>, es. /prezzo 4402.15.\n"
                    "Finche' non lo scrivi, SL e TP sono quelli del prezzo del segnale.")
        for ts, b in df[df.index > start].iterrows():
            outcome, slip, adverse_usd = core.step_outcome(op["loser"], op["entry"], b["high"], b["low"], sl_usd, slip_usd)
            if slip:
                stats["slip_alerts"] += 1
                notifier.send_notification(
                    "ATTENZIONE SLIPPAGE\n"
                    f"Segnale delle {label}: nella candela delle {core.to_rome(ts):%H:%M} il prezzo ha percorso "
                    f"{core.fmt_usd(adverse_usd)} contro il perdente, oltre il limite di "
                    f"{core.fmt_usd(slip_usd)}.\nVerifica subito il fill reale sul broker."
                )
            if outcome in ("SL", "TP", "AMBIGUO"):
                exit_price = loser["sl"] if outcome == "SL" else loser["tp"]
                pnl = -sl_usd if outcome == "SL" else config.TP_USD
                stats[outcome] += 1
                stats["pnl_usd"] += pnl
                st["tp_streak"] = (st.get("tp_streak", 0) + 1) if outcome == "TP" else 0
                stop_n = getattr(config, "STOP_AFTER_TP_STREAK", 0)
                if outcome == "TP" and stop_n and st["tp_streak"] >= stop_n:
                    st["done_today"] = True
                    notifier.send_notification(
                        f"STOP SEGNALI: {st['tp_streak']} TP di fila. Per oggi nessun altro segnale."
                    )
                if outcome == "SL":
                    txt = (f"SL TOCCATO sul segnale delle {label} "
                           f"({core.fmt_usd(-sl_usd, True)}).\n"
                           f"Lo speculare e' in TP ({core.fmt_usd(sl_usd * r, True)}): chiudi entrambe se non gia' fatto.\n")
                    st["loss_today"] = st.get("loss_today", 0.0) + sl_usd
                    target = core.daily_target(stats)
                    nxt = core.next_sl_usd(st["loss_today"], stats["pnl_usd"], target)
                    netto = core.target_mode() == "netto"
                    late = op_was_late(op)
                    if (not target or nxt is None) and late:
                        st["await_saldo"] = True
                        txt += ("ESECUZIONE IN RITARDO: non dichiaro l'obiettivo raggiunto. "
                                "Scrivi /saldo <saldo reale di oggi> per confermarlo.")
                    elif not target or nxt is None:
                        st["done_today"] = True      # obiettivo del giorno raggiunto: basta
                        if target:
                            txt += ("OBIETTIVO GIORNALIERO RAGGIUNTO: saldo di oggi " + core.fmt_usd(stats["pnl_usd"], True) + ". " if netto
                                    else "OBIETTIVO GIORNALIERO RAGGIUNTO: " + core.fmt_usd(st["loss_today"]) + ". ")
                        txt += "Per oggi hai finito: nessun altro segnale."
                    else:
                        done_txt = (f"saldo di oggi {core.fmt_usd(stats['pnl_usd'], True)} su {core.fmt_usd(-target, True)}" if netto
                                    else f"{core.fmt_usd(st['loss_today'])} su {core.fmt_usd(target)}")
                        txt += (f"Obiettivo giornaliero: {done_txt}. "
                                f"Il prossimo segnale avra' SL {core.fmt_usd(nxt)}.")
                elif outcome == "TP":
                    txt = (f"ESITO DA EVITARE sul segnale delle {label}: TP toccato sul perdente "
                           f"({core.fmt_usd(config.TP_USD, True)}).\n"
                           f"Lo speculare e' in SL ({core.fmt_usd(-config.TP_USD * r, True)}): chiudi entrambe se non gia' fatto.\n"
                           + ("Per oggi hai finito: nessun altro segnale." if (config.STOP_AFTER_EXECUTION and not config.DAILY_LOSS_TARGET_USD)
                              else "Cerco un nuovo segnale se c'e' ancora tempo (max " f"{config.MAX_SIGNALS_PER_DAY} al giorno)."
                                   + (f"\nSaldo di oggi {core.fmt_usd(stats['pnl_usd'], True)}: il prossimo SL sara' "
                                      f"{core.fmt_usd(core.next_sl_usd(st.get('loss_today', 0.0), stats['pnl_usd'], core.daily_target(stats)) or 0)} "
                                      f"per chiudere la giornata a {core.fmt_usd(-core.daily_target(stats), True)}."
                                      if core.target_mode() == "netto" and config.DAILY_LOSS_TARGET_USD else "")))
                else:
                    txt = (f"Segnale delle {label}: SL e TP toccati nella stessa candela M5, ordine non ricostruibile.\n"
                           "Controlla sul broker come si sono chiuse le due gambe.")
                notifier.send_notification(f"{txt}\nCandela {core.to_rome(ts):%H:%M} | livello {p2(exit_price)}")
                resolved = True
                break
        if resolved:
            continue

        # nessun SL/TP: chiusura forzata a fine sessione (o a inizio giorno dopo, se rimasto aperto)
        if core.at_or_past_force_close(now_rome) or core.to_rome(start).date() != now_rome.date():
            last_close = float(df["close"].iloc[-1])
            pnl = core.pnl_usd(op["loser"], op["entry"], last_close)
            stats["CHIUSURA"] += 1
            stats["pnl_usd"] += pnl
            extra = ""
            if (config.DAILY_LOSS_TARGET_USD and core.target_mode() == "netto"
                    and core.next_sl_usd(st.get("loss_today", 0.0), stats["pnl_usd"], core.daily_target(stats)) is None):
                if op_was_late(op):
                    st["await_saldo"] = True
                    extra = "\nESECUZIONE IN RITARDO: obiettivo non dichiarato. Scrivi /saldo <saldo reale>."
                else:
                    st["done_today"] = True
                    extra = f"\nOBIETTIVO GIORNALIERO RAGGIUNTO: saldo di oggi {core.fmt_usd(stats['pnl_usd'], True)}."
            notifier.send_notification(
                f"CHIUSURA AUTOMATICA {config.FORCE_CLOSE:%H:%M}\n"
                f"Segnale delle {label}: perdente chiuso a ~{p2(last_close)}: {core.fmt_usd(pnl, True)}. "
                f"Speculare: {core.fmt_usd(-pnl * r, True)} (prima di spread/commissioni)." + extra
            )
            continue
        remaining.append(op)

    st["positions"] = remaining


# ---------- nuovo segnale ----------
def handle_news(st, now_rome, now_utc):
    """Aggiorna il calendario, manda l'elenco del giorno e avvisa se c'e' una posizione aperta vicino a una notizia."""
    if not config.NEWS_FILTER:
        st["news_events"] = []
        return
    events, ok = news.refresh(st, now_utc)
    st["news_events"] = events          # solo per questa esecuzione (tolto prima di salvare)
    st["news_ok"] = ok
    if not st.get("news_day_sent") and core.minutes_of(now_rome) >= core.minutes_of(config.SIGNAL_START) - 20:
        today = news.of_day(events, st["day"], core.to_rome)
        if not ok:
            notifier.send_notification(
                "CALENDARIO NOTIZIE NON DISPONIBILE: oggi non posso evitare le notizie forti. Controllale tu prima di aprire."
                + (" Nuovi segnali bloccati finche' non torna." if config.NEWS_BLOCK_IF_UNAVAILABLE else ""))
        elif today:
            notifier.send_notification(
                "NOTIZIE FORTI DI OGGI (ora IT):\n" + "\n".join(news.label(e, core.to_rome) for e in today)
                + f"\nNessun nuovo segnale da {config.NEWS_BLOCK_BEFORE_MIN} min prima a {config.NEWS_BLOCK_AFTER_MIN} min dopo ciascuna.")
        st["news_day_sent"] = True
    if any(op.get("confirmed", True) for op in st["positions"]):
        for e in news.upcoming(events, now_utc, config.NEWS_ALERT_OPEN_MIN):
            key = e["t"] + e["title"]
            if key in st.get("news_alerted", []):
                continue
            st.setdefault("news_alerted", []).append(key)
            notifier.send_notification(
                f"NOTIZIA FORTE IN ARRIVO: {news.label(e, core.to_rome)}\n"
                "Hai una posizione aperta: durante la notizia il prezzo puo' saltare oltre lo stop.\n"
                "Valuta se chiuderla prima (poi premi Fatto se per oggi hai finito).")


def maybe_new_signal(st, df, now_rome):
    if st["paused"] or st.get("done_today") or st.get("state_lost"):
        return
    if config.NEWS_FILTER:
        now_utc = now_rome.tz_convert("UTC").tz_localize(None).to_pydatetime()
        if not st.get("news_ok", True) and config.NEWS_BLOCK_IF_UNAVAILABLE:
            return
        ev = news.blocking_event(st.get("news_events", []), now_utc)
        if ev:
            print("Segnali sospesi: notizia forte vicina.")
            return
    if config.SINGLE_POSITION and st["positions"]:
        return  # una posizione alla volta: aspetto l'esito di quella aperta
    if config.MAX_SIGNALS_PER_DAY and st["signals_today"] >= config.MAX_SIGNALS_PER_DAY:
        return
    if st.get("await_saldo"):
        return  # esecuzione in ritardo: nessun segnale finche' non scrivi /saldo
    if st.get("signals_sent", 0) >= getattr(config, "MAX_SIGNALS_SENT_PER_DAY", 6):
        return

    last_start = df.index[-1]
    end_rome = core.candle_end_rome(last_start)
    age_min = (now_rome - end_rome).total_seconds() / 60
    if age_min > config.MAX_SIGNAL_AGE_MIN or age_min < -1:
        return  # dati non freschi (mercato chiuso o ritardo): troppo tardi per entrare
    net_today = st["stats"]["pnl_usd"]
    sl_pre = core.next_sl_usd(st.get("loss_today", 0.0), net_today, core.daily_target(st["stats"]))
    if not core.signal_allowed(end_rome) or not core.signal_allowed(now_rome):   # nessun segnale dopo LAST_SIGNAL_TIME (17:00), sempre
        return
    if st["last_signal_candle"] == str(last_start):
        return
    gap = None
    if st["last_signal_candle"]:
        gap = (last_start - pd.Timestamp(st["last_signal_candle"])).total_seconds() / 60
    if not core.gap_ok(gap):
        return

    sl_usd = core.next_sl_usd(st.get("loss_today", 0.0), net_today, core.daily_target(st["stats"]))
    slip_usd = core.slip_usd_for(net_today)
    if sl_usd is None:
        st["done_today"] = True
        return
    completion = sl_usd < config.SL_USD - 0.5
    level_max = 2 if completion else core.max_relax_level(st["signals_today"], core.minutes_of(end_rome))
    sig = strategy_hedge.check_last(df, relax=level_max)
    if not sig and completion:
        sig = strategy_hedge.fallback_signal(df)     # SL di completamento: parte subito, direzione dal trend
    if not sig:
        return

    loser, mirror = core.levels(sig["price"], sig["loser"], sl_usd, slip_usd)
    st["signals_today"] += 1
    st["signals_sent"] = st.get("signals_sent", 0) + 1
    prev_candle = st["last_signal_candle"]
    st["last_signal_candle"] = str(last_start)
    text = signal_message(sig, loser, mirror, end_rome, sl_usd, st.get("loss_today", 0.0), net_today, slip_usd).replace("{n}", str(st["signals_today"]))
    if notifier.send_notification(text):
        st["positions"].append({
            "candle_start": str(last_start), "loser": sig["loser"], "entry": sig["price"],
            "relax": sig.get("relax", 0),
            "sl_usd": sl_usd,
            "slip_usd": slip_usd,
            "confirmed": not config.REQUIRE_CONFIRMATION,
        })
        print("Segnale inviato.")
    else:
        st["signals_today"] -= 1  # invio fallito: riprovo alla prossima esecuzione
        st["last_signal_candle"] = prev_candle


def parse_usd(txt):
    """Accetta -1200, -1200,50, -1.200, +800 (dollari). None se non e' un numero sensato."""
    t = txt.replace(" ", "").replace("$", "").replace("USD", "")
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if abs(v) <= 50000 else None


def set_day_balance(st, arg):
    """/saldo -1200: chiude a mano la posizione aperta e imposta il saldo di oggi (conto virtuale, $).
    I segnali successivi recuperano fino all'obiettivo giornaliero, come se il saldo fosse quello reale."""
    if not arg:
        notifier.send_notification(
            f"Saldo di oggi: {core.fmt_usd(st['stats']['pnl_usd'], True)}. "
            "Per cambiarlo scrivi /saldo <valore>, per esempio /saldo -1200 (conto virtuale, in dollari).")
        return
    val = parse_usd(arg)
    if val is None:
        notifier.send_notification("Valore non valido. Esempio: /saldo -1200")
        return
    closed = len(st["positions"])
    st["positions"] = []
    st["stats"]["pnl_usd"] = float(val)
    st["stats"]["CHIUSURA"] = st["stats"].get("CHIUSURA", 0) + closed
    st["loss_today"] = max(0.0, -float(val))
    nxt = core.next_sl_usd(st["loss_today"], st["stats"]["pnl_usd"], core.daily_target(st["stats"]))
    st["done_today"] = nxt is None
    st["await_saldo"] = False
    if nxt is None:
        tail = "Obiettivo raggiunto: nessun altro segnale oggi."
    else:
        tail = (f"Prossimo segnale: SL {core.fmt_usd(nxt)} "
                f"(obiettivo di oggi {core.fmt_usd(-core.daily_target(st['stats']), True)}).")
    notifier.send_notification(
        f"SALDO AGGIORNATO: oggi {core.fmt_usd(val, True)} sul conto virtuale.\n"
        + (f"Posizione aperta chiusa a mano ({closed}).\n" if closed else "Nessuna posizione aperta.\n")
        + tail)


# ---------- comandi e riepilogo ----------
def handle_commands(st):
    cmds, st["tg_offset"] = notifier.fetch_commands(st["tg_offset"])
    for full in cmds:
        c, _, arg = full.partition(" ")
        if c in ("/prezzo", "/p", "/ingresso"):
            set_entry_price(st, arg.strip())
        elif c in ("/saldo", "/chiuso"):
            set_day_balance(st, arg.strip())
        elif c in ("/stop", "/ferma", "/pausa"):
            st["paused"] = True
            notifier.send_notification("Nuovi segnali in pausa. I segnali aperti restano monitorati. /riprendi per riattivare.")
        elif c == "/stato-ok":
            st["state_lost"] = False
            notifier.send_notification("Stato confermato. Nuovi segnali riattivati dal prossimo ciclo.")
        elif c == "/riprendi":
            st["paused"] = False
            st["done_today"] = False
            notifier.send_notification("Segnali riattivati.")
        elif c == "/noneseguito":
            pend = [op for op in st["positions"] if not op.get("confirmed", True)]
            if not pend:
                notifier.send_notification("Nessun segnale in attesa: niente da annullare.")
            for op in pend:
                st["positions"].remove(op)
                st["signals_today"] = max(0, st["signals_today"] - 1)
                notifier.send_notification("Segnale annullato: non lo seguo e non conta nelle statistiche.")
        elif c in ("/eseguito", "/preso", "/ok"):
            pend = [op for op in st["positions"] if not op.get("confirmed", True)]
            if not pend:
                notifier.send_notification("Nessun segnale in attesa di conferma.")
            for op in pend:
                op["confirmed"] = True
                op["confirmed_at"] = pd.Timestamp.now(tz=config.TIMEZONE).isoformat()
                if config.STOP_AFTER_EXECUTION:
                    st["done_today"] = True
                lab = core.candle_end_rome(pd.Timestamp(op["candle_start"])).strftime("%H:%M")
                notifier.send_notification(f"Ricevuto: segnale delle {lab} eseguito. Lo monitoro fino a SL/TP/{config.FORCE_CLOSE:%H:%M}. Ora scrivi /prezzo <prezzo reale>, es. /prezzo 4402.15."
                                           + (" Nessun altro segnale oggi." if config.STOP_AFTER_EXECUTION else ""))
        elif c == "/fatto":
            st["done_today"] = True
            notifier.send_notification("Ricevuto: obiettivo SL di oggi segnato come fatto. Nessun altro segnale fino a domani "
                                       "(i segnali aperti restano monitorati). /riprendi per riattivare.")
        elif c == "/stato":
            s = st["stats"]
            notifier.send_notification(
                f"STATO {st['day']}\n"
                + (f"Saldo di oggi sul virtuale: {core.fmt_usd(st['stats']['pnl_usd'], True)} | obiettivo {core.fmt_usd(-config.DAILY_LOSS_TARGET_USD, True)} | "
                   if core.target_mode() == "netto" else
                   f"Perdita cumulata oggi: {core.fmt_usd(st.get('loss_today', 0.0))} su {core.fmt_usd(config.DAILY_LOSS_TARGET_USD)} | ")
                + ("STATO PERSO: nuovi segnali bloccati, scrivi /stato-ok dopo aver controllato il broker\n" if st.get("state_lost") else "")
                + f"Segnali oggi: {st['signals_today']} | "
                f"Pausa: {'si' if st['paused'] else 'no'} | Fatto: {'si' if st.get('done_today') else 'no'}\n"
                f"Esiti: SL {s['SL']} | TP {s['TP']} | Chiusura {s['CHIUSURA']} | Ambigui {s['AMBIGUO']}\n"
                f"SL virtuale toccato oggi: {'si' if s['SL'] else 'non ancora'}\n"
                f"P&L perdente (virtuale): {core.fmt_usd(s['pnl_usd'], True)} | "
                f"speculare (reale): {core.fmt_usd(-s['pnl_usd'] * config.MIRROR_LOT_RATIO, True)}\n"
                f"Segnali seguiti: {sum(1 for o in st['positions'] if o.get('confirmed', True))} | "
                f"in attesa di conferma: {sum(1 for o in st['positions'] if not o.get('confirmed', True))}"
            )


def parse_price(txt):
    """Accetta 4402.15, 4402,15, 4.402,15 e 4,402.15."""
    t = txt.replace(" ", "")
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def set_entry_price(st, arg):
    """/prezzo 4402.15: il tuo prezzo reale di ingresso. Ricalcola SL e TP esatti e il bot segue quei livelli."""
    price = parse_price(arg) if arg else None
    if price is None:
        notifier.send_notification("Scrivi il prezzo a cui sei entrato, per esempio: /prezzo 4402.15 (o solo 4402.15).")
        return
    if not st["positions"]:
        notifier.send_notification("Nessun segnale aperto o in attesa: il prezzo non e' stato associato a niente.")
        return
    op = st["positions"][-1]
    ref = op.get("signal_entry", op["entry"])
    dist = abs(price - ref)
    if dist > PRICE_MAX_DIST:
        notifier.send_notification(
            f"NON CONFERMATO: prezzo {p2(price)} distante {dist:.2f} punti dal segnale ({p2(ref)}). "
            f"Confermo solo entro {PRICE_MAX_DIST} punti. Il segnale non cambia: se hai scritto male il prezzo, riscrivi /prezzo corretto; "
            "se sei entrato fuori soglia, premi /noneseguito.")
        return
    was_pending = not op.get("confirmed", True)
    op["signal_entry"] = ref
    op["entry"] = price
    op["confirmed"] = True
    op["price_set"] = True
    if was_pending and config.STOP_AFTER_EXECUTION:
        st["done_today"] = True
    sl_usd = op.get("sl_usd") or config.SL_USD
    slip_usd = op.get("slip_usd") or config.SLIPPAGE_MAX_USD
    loser, mirror = core.levels(price, op["loser"], sl_usd, slip_usd)
    mt5 = lambda usd: round(usd / config.USD_PER_POINT * 100)      # punti MT5 (0,01) con 2 decimali
    lab = core.candle_end_rome(pd.Timestamp(op["candle_start"])).strftime("%H:%M")
    notifier.send_notification(
        f"LIVELLI ESATTI per il tuo ingresso a {p2(price)} (segnale delle {lab})"
        + (" - segnato come eseguito" if was_pending else "") + "\n\n"
        f"VIRTUALE {op['loser']} {config.LOT_SIZE}:\n"
        f"  SL {p2(loser['sl'])}  ({core.fmt_usd(-sl_usd, True)}, {mt5(sl_usd)} punti MT5)\n"
        f"  TP {p2(loser['tp'])}  ({core.fmt_usd(config.TP_USD, True)}, {mt5(config.TP_USD)} punti MT5)\n"
        f"  limite da non raggiungere {p2(loser['slip'])}\n\n"
        f"REALE {mirror['dir']} {config.MIRROR_LOT}:\n"
        f"  TP {p2(mirror['tp'])}\n"
        f"  SL {p2(mirror['sl'])}\n\n"
        "Da ora seguo questi livelli. Se hai sbagliato, riscrivi il prezzo."
    )


def maybe_morning(st, now_rome):
    """Messaggio del mattino: conferma che il bot e' attivo prima dell'apertura della finestra."""
    lead = getattr(config, "MORNING_PING_MIN", 5)
    if not lead or st.get("morning_sent") or st.get("paused"):
        return
    m, start = core.minutes_of(now_rome), core.minutes_of(config.SIGNAL_START)
    if start - lead <= m < start + 60:
        st["morning_sent"] = True
        last = getattr(config, "LAST_SIGNAL_TIME", None)
        notifier.send_notification(
            f"Buongiorno: bot attivo. Primo segnale possibile dalle {config.SIGNAL_START:%H:%M}.\n"
            f"Oggi fino a {config.MAX_SIGNALS_PER_DAY} segnali, l'ultimo entro le {(last or config.SIGNAL_END):%H:%M}. "
            f"SL {core.fmt_usd(config.SL_USD)} | TP {core.fmt_usd(config.TP_USD)} | conferma entro {config.CONFIRM_TIMEOUT_MIN} min.\n"
            "Procedura: apri, premi Eseguito, scrivi /prezzo <prezzo reale>."
        )


def maybe_summary(st, now_rome):
    if st["summary_sent"] or not core.at_or_past_force_close(now_rome) or st["positions"]:
        return
    if st["signals_today"] == 0:
        notifier.send_notification(f"RIEPILOGO {st['day']}\nNessun segnale oggi: obiettivo SL NON raggiunto.")
        st["summary_sent"] = True
        return
    s = st["stats"]
    notifier.send_notification(
        f"RIEPILOGO {st['day']}\n"
        f"Segnali: {st['signals_today']} | SL {s['SL']} | TP {s['TP']} | Chiusura {s['CHIUSURA']} | Ambigui {s['AMBIGUO']}\n"
        f"Obiettivo SL del giorno (virtuale): {'RAGGIUNTO' if s['SL'] else 'NON raggiunto'}\n"
        f"P&L perdente (virtuale): {core.fmt_usd(s['pnl_usd'], True)}\n"
        f"P&L speculare (reale, lotti x{config.MIRROR_LOT_RATIO:g}): "
        f"{core.fmt_usd(-s['pnl_usd'] * config.MIRROR_LOT_RATIO, True)} (prima di spread/commissioni)"
    )
    st["summary_sent"] = True


# ---------- main ----------
def run_production(now_rome=None):
    now_rome = now_rome if now_rome is not None else pd.Timestamp.now(tz=config.TIMEZONE)
    now_utc = now_rome.tz_convert("UTC").tz_localize(None)
    if now_rome.weekday() >= 5:
        return  # sabato/domenica: mercato chiuso

    st = load_state(now_rome.strftime("%Y-%m-%d"))
    if st.get("state_lost") and not st.get("state_lost_alerted"):
        st["state_lost_alerted"] = True
        notifier.send_notification(
            "STATO PERSO: il file di stato del bot manca o non si legge. Posizioni aperte e contatori del giorno sono azzerati.\n"
            "Controlla sul broker le posizioni aperte.\n"
            "NUOVI SEGNALI BLOCCATI finche' non scrivi /stato-ok (lo sblocco solo dopo aver controllato).\n"
            "Se e' il primo avvio del bot, nessun problema: scrivi /stato-ok.")
    handle_commands(st)
    handle_news(st, now_rome, now_utc.to_pydatetime())
    maybe_morning(st, now_rome)

    needs_data = bool(st["positions"]) or core.in_signal_window(now_rome)
    if needs_data:
        df = download_candles(now_utc)
        if df is not None:
            manage_positions(st, df, now_rome)
            maybe_new_signal(st, df, now_rome)
        elif st["positions"] and core.at_or_past_force_close(now_rome):
            notifier.send_notification(
                f"CHIUSURA {config.FORCE_CLOSE:%H:%M}: dati non disponibili, chiudi a mano tutte le posizioni aperte."
            )
            st["positions"] = []

    maybe_summary(st, now_rome)
    st.pop("news_events", None)
    save_state(st)


if __name__ == "__main__":
    run_production()
