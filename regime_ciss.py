# ==========================================
# TEST REGIME CISS (un'ipotesi, dati giornalieri)
# ==========================================
# Ipotesi fissata prima dei dati: nei giorni di stress finanziario alto (CISS del giorno
# precedente nel quartile piu' alto del primo 60% della serie) l'oro ha un range giornaliero diverso.
# Il CISS del giorno precedente evita di usare un dato non ancora noto a inizio giornata.
# Scelta sul primo 60%, verifica sull'ultimo 40%. Esito: PASSA solo se la verifica e' significativa
# (p < 0.05) e ha lo stesso segno del campione di scelta.

import io
import math
import os
import sys

import numpy as np
import pandas as pd
import requests

CISS_URL = "https://data-api.ecb.europa.eu/service/data/CISS/D.U2.Z0Z.4F.EC.SS_CIN.IDX"
TD_URL = "https://api.twelvedata.com/time_series"
TRAIN_FRAC = 0.6
ALPHA = 0.05


def fetch_ciss():
    r = requests.get(CISS_URL, params={"format": "csvdata"}, timeout=60)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    df = df[["TIME_PERIOD", "OBS_VALUE"]].dropna()
    df["date"] = pd.to_datetime(df["TIME_PERIOD"])
    return df.set_index("date")["OBS_VALUE"].astype(float).sort_index()


def fetch_gold_daily():
    key = os.getenv("TWELVE_DATA_API_KEY")
    if not key:
        sys.exit("TWELVE_DATA_API_KEY mancante.")
    r = requests.get(TD_URL, params={"symbol": "XAU/USD", "interval": "1day", "outputsize": 5000,
                                     "timezone": "UTC", "order": "ASC", "apikey": key}, timeout=30)
    data = r.json()
    if "values" not in data:
        sys.exit(f"Twelve Data: {str(data)[:200]}")
    g = pd.DataFrame(data["values"])
    g["date"] = pd.to_datetime(g["datetime"])
    for c in ("open", "high", "low", "close"):
        g[c] = pd.to_numeric(g[c])
    return g.set_index("date").sort_index()


def welch_p(a, b):
    """Differenza di medie, z e p (due code, approssimazione normale: campioni grandi)."""
    ma, mb = a.mean(), b.mean()
    se = math.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    z = (ma - mb) / se
    return ma - mb, z, math.erfc(abs(z) / math.sqrt(2))


def prop_p(x, y):
    """Differenza di proporzioni (giorni rialzisti) con z e p (due code)."""
    p1, p2 = x.mean(), y.mean()
    pool = (x.sum() + y.sum()) / (len(x) + len(y))
    se = math.sqrt(pool * (1 - pool) * (1 / len(x) + 1 / len(y)))
    z = (p1 - p2) / se if se > 0 else 0.0
    return p1 - p2, z, math.erfc(abs(z) / math.sqrt(2))


def analyze(ciss, gold):
    d = pd.DataFrame({"ciss": ciss}).join(gold[["open", "high", "low", "close"]], how="inner").dropna()
    d["ciss_prev"] = d["ciss"].shift(1)          # dato noto a inizio giornata
    d["range_pct"] = (d["high"] - d["low"]) / d["open"] * 100
    d["up"] = (d["close"] > d["open"]).astype(float)
    d = d.dropna()
    cut = int(len(d) * TRAIN_FRAC)
    train, test = d.iloc[:cut], d.iloc[cut:]
    q = train["ciss_prev"].quantile(0.75)
    out = [f"Giorni totali: {len(d)} (scelta {len(train)}, verifica {len(test)})",
           f"Soglia stress alto (quartile 75%, scelta): CISS > {q:.4f}"]
    verdict_ok = True
    for name, part in (("SCELTA", train), ("VERIFICA", test)):
        hi, lo = part[part["ciss_prev"] >= q], part[part["ciss_prev"] < q]
        if len(hi) < 30 or len(lo) < 30:
            out.append(f"{name}: campioni insufficienti (alto {len(hi)}, basso {len(lo)})")
            verdict_ok = False
            continue
        diff, z, p = welch_p(hi["range_pct"], lo["range_pct"])
        pdiff, pz, pp = prop_p(hi["up"], lo["up"])
        out.append(f"{name}: range medio stress alto {hi['range_pct'].mean():.3f}% (n={len(hi)}) | "
                   f"basso {lo['range_pct'].mean():.3f}% (n={len(lo)}) | diff {diff:+.3f} p={p:.4f}")
        out.append(f"{name}: giorni rialzisti stress alto {hi['up'].mean():.1%} | basso {lo['up'].mean():.1%} "
                   f"| diff {pdiff:+.1%} p={pp:.4f} (descrittivo, non nel verdetto)")
        if name == "SCELTA":
            train_sign = np.sign(diff)
        else:
            test_diff, test_p = diff, p
    same_sign = verdict_ok and np.sign(test_diff) == train_sign
    passa = verdict_ok and test_p < ALPHA and same_sign
    out.append(f"VERDETTO: {'PASSA' if passa else 'NON PASSA'} "
               f"(verifica p={test_p:.4f} < {ALPHA}: {test_p < ALPHA}, stesso segno della scelta: {same_sign})"
               if verdict_ok else "VERDETTO: NON PASSA (campioni insufficienti)")
    return "\n".join(out)


def main():
    ciss = fetch_ciss()
    gold = fetch_gold_daily()
    print(analyze(ciss, gold))


if __name__ == "__main__":
    main()
