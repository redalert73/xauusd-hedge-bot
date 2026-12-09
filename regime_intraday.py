# ==========================================
# TEST INTRADAY: nei giorni di stress alto (CISS) la strategia attuale tocca piu' spesso lo SL prima del TP?
# ==========================================
# Ipotesi fissata prima dei dati: quota di SL prima del TP maggiore nei giorni di stress alto.
# Usa i trade del backtest sequenziale (stesse regole del live). Lo stress e' il CISS del giorno
# precedente nel quartile piu' alto dei giorni del primo 60% del periodo (scelta).
# Verifica sull'ultimo 40%. PASSA se, in verifica, la differenza e' positiva con p < 0.05
# e ha lo stesso segno della scelta. Il verdetto non dice nulla sulla quota di SL assoluta.

import math
import os
import sys
import time

import numpy as np
import pandas as pd
import requests

import config
import backtest_hedge as bh
from regime_ciss import fetch_ciss

PAGES = 60            # circa tre anni di M5 (60 pagine da 5000 candele, circa 65 minuti)
TRAIN_FRAC = 0.6
ALPHA = 0.05
MIN_N = 30


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h, c + h


def two_prop(k1, n1, k2, n2):
    p1, p2 = k1 / n1, k2 / n2
    pool = (k1 + k2) / (n1 + n2)
    se = math.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2)) if 0 < pool < 1 else 0.0
    z = (p1 - p2) / se if se > 0 else 0.0
    return p1 - p2, z, math.erfc(abs(z) / math.sqrt(2))


def fetch_history(pages):
    """Come bh.fetch_history ma con attesa di 65 s: il piano gratuito conta i crediti per minuto."""
    key = os.getenv("TWELVE_DATA_API_KEY")
    if not key:
        sys.exit("TWELVE_DATA_API_KEY mancante.")
    frames, end = [], None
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
        end = (part["datetime"].min() - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
        print(f"Pagina {k + 1}/{pages}: {len(part)} candele fino a {part['datetime'].min()}")
        time.sleep(65)
    if not frames:
        sys.exit("Nessun dato scaricato.")
    return bh.clean(pd.concat(frames))


def analyze(df, ciss):
    ctx = bh.Ctx(df)
    trades = bh.sequential_trades(ctx, df)
    rows = []
    for t in trades:
        if t["result"] not in ("SL", "TP"):
            continue
        ts = df.index[t["i"]]
        day = ts.tz_localize("UTC").tz_convert(config.TIMEZONE).date()
        rows.append((pd.Timestamp(day), t["result"] == "SL"))
    if not rows:
        return "Nessun trade risolto (SL o TP): impossibile valutare."
    tr = pd.DataFrame(rows, columns=["date", "sl"]).sort_values("date")
    cut_date = tr["date"].iloc[int(len(tr) * TRAIN_FRAC)]
    ciss_prev = ciss.shift(1).dropna()
    q = ciss_prev[ciss_prev.index < cut_date].quantile(0.75)
    tr["ciss"] = tr["date"].map(ciss_prev)
    n_before = len(tr)
    tr = tr.dropna(subset=["ciss"])          # giorni senza CISS: esclusi, non contati come "normali"
    tr["stress"] = tr["ciss"] >= q
    k_all, n_all = int(tr["sl"].sum()), len(tr)
    out = [f"Trade risolti: {n_all} (SL {k_all}, TP {n_all - k_all}) | SL prima del TP: {k_all / n_all:.1%}",
           f"Trade con CISS disponibile: {len(tr)} su {n_before} | ultimo CISS: {ciss.index[-1].date()}",
           f"Soglia stress alto (scelta): CISS > {q:.4f}"]
    verdict = {"train": None, "test": None}
    for name, part in (("SCELTA", tr[tr["date"] < cut_date]), ("VERIFICA", tr[tr["date"] >= cut_date])):
        hi, lo = part[part["stress"]], part[~part["stress"]]
        if len(hi) < MIN_N or len(lo) < MIN_N:
            out.append(f"{name}: campioni insufficienti (stress {len(hi)}, normale {len(lo)})")
            continue
        kh, nh = int(hi["sl"].sum()), len(hi)
        kl, nl = int(lo["sl"].sum()), len(lo)
        diff, z, p = two_prop(kh, nh, kl, nl)
        ci = wilson(kh, nh)
        out.append(f"{name}: SL in stress {kh / nh:.1%} (n={nh}, IC95 {ci[0]:.1%}-{ci[1]:.1%}) | "
                   f"normale {kl / nl:.1%} (n={nl}) | diff {diff:+.1%} p={p:.4f}")
        verdict[name.lower().replace("verifica", "test").replace("scelta", "train")] = (diff, p)
    tt, tp_ = verdict["test"] or (0.0, 1.0)
    tr_diff = (verdict["train"] or (0.0, 1.0))[0]
    passa = verdict["test"] is not None and tt > 0 and tp_ < ALPHA and np.sign(tt) == np.sign(tr_diff)
    out.append(f"VERDETTO: {'PASSA' if passa else 'NON PASSA'}")
    return "\n".join(out)


def main():
    df = fetch_history(PAGES)
    ciss = fetch_ciss()
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(analyze(df, ciss))


if __name__ == "__main__":
    main()
