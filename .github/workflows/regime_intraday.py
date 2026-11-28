# ==========================================
# TEST INTRADAY: nei giorni di stress alto (CISS) la strategia attuale tocca piu' spesso lo SL prima del TP?
# ==========================================
# Ipotesi fissata prima dei dati: quota di SL prima del TP maggiore nei giorni di stress alto.
# Usa i trade del backtest sequenziale (stesse regole del live). Lo stress e' il CISS del giorno
# precedente nel quartile piu' alto dei giorni del primo 60% del periodo (scelta).
# Verifica sull'ultimo 40%. PASSA se, in verifica, la differenza e' positiva con p < 0.05
# e ha lo stesso segno della scelta. Il verdetto non dice nulla sulla quota di SL assoluta.

import math
import sys

import numpy as np
import pandas as pd

import config
import backtest_hedge as bh
from regime_ciss import fetch_ciss

PAGES = 20            # circa un anno di M5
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
    tr["stress"] = tr["date"].map(lambda d: ciss_prev.get(d, np.nan) >= q)
    tr = tr.dropna(subset=["stress"])
    tr["stress"] = tr["stress"].astype(bool)
    k_all, n_all = int(tr["sl"].sum()), len(tr)
    out = [f"Trade risolti: {n_all} (SL {k_all}, TP {n_all - k_all}) | SL prima del TP: {k_all / n_all:.1%}",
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
    df = bh.fetch_history(PAGES)
    ciss = fetch_ciss()
    print(f"Dati M5: {len(df)} candele dal {df.index[0]} al {df.index[-1]} (UTC)")
    print(analyze(df, ciss))


if __name__ == "__main__":
    main()
