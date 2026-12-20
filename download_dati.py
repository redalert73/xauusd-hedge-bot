# ==========================================
# DOWNLOAD DATI GRATUITI PER L'ANALISI DELL'ORO (eseguito su GitHub Actions)
# ==========================================
# Ogni fonte e' indipendente: se una fallisce, le altre continuano. Lo stato finale e' in data/LEGGIMI.txt.
# Limiti noti di Yahoo Finance: 5m e 15m solo ultimi 60 giorni, 1h ultimi 730 giorni, daily tutto lo storico.

import io
import os
import datetime as dt

import pandas as pd
import requests

OUT = "data"
TIMEOUT = 60
status = []


def save(df, name):
    os.makedirs(OUT, exist_ok=True)
    df.to_csv(os.path.join(OUT, name))
    status.append(f"OK      {name}: {len(df)} righe, dal {df.index[0]} al {df.index[-1]}")


def fail(name, e):
    status.append(f"ERRORE  {name}: {type(e).__name__} {str(e)[:150]}")


def yahoo(ticker, interval, period, name):
    try:
        import yfinance as yf
        df = yf.download(ticker, interval=interval, period=period, auto_adjust=False, progress=False)
        if df.empty:
            raise ValueError("nessun dato")
        df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
        save(df, name)
    except Exception as e:
        fail(name, e)


def fred(series):
    name = f"fred_{series}.csv"
    try:
        r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}", timeout=TIMEOUT)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text), index_col=0, parse_dates=True)
        save(df, name)
    except Exception as e:
        fail(name, e)


def cftc_corrente():
    """Rapporto COT corrente (settimanale, legacy futures only): righe dell'oro COMEX, testo grezzo."""
    name = "cftc_cot_gold_corrente.txt"
    try:
        r = requests.get("https://www.cftc.gov/dea/newcot/deafut.txt", timeout=TIMEOUT)
        r.raise_for_status()
        righe = [l for l in r.text.splitlines() if "GOLD - COMMODITY EXCHANGE" in l.upper()]
        if not righe:
            raise ValueError("nessuna riga oro trovata")
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
            f.write("\n".join(righe) + "\n")
        status.append(f"OK      {name}: {len(righe)} righe (formato CFTC, senza intestazione)")
    except Exception as e:
        fail(name, e)


def cftc_gold(years):
    """Rapporto COT legacy (posizioni per tipo di trader) per il contratto oro COMEX, anni indicati."""
    name = "cftc_cot_gold.csv"
    frames = []
    for y in years:
        try:
            r = requests.get(f"https://www.cftc.gov/files/dea/history/deahistfo{y}.zip", timeout=TIMEOUT)
            r.raise_for_status()
            import zipfile
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                txt = z.read(z.namelist()[0]).decode("latin-1")
            d = pd.read_csv(io.StringIO(txt), low_memory=False)
            d = d[d["Market and Exchange Names"].astype(str).str.contains("GOLD", case=False)
                  & d["Market and Exchange Names"].astype(str).str.contains("COMMODITY EXCHANGE", case=False)]
            frames.append(d)
        except Exception as e:
            fail(f"CFTC {y}", e)
    if frames:
        save(pd.concat(frames).reset_index(drop=True).set_index("As of Date in Form YYYY-MM-DD"), name)
    else:
        status.append(f"ERRORE  {name}: nessun anno scaricato")


def main():
    now = dt.date.today()

    # Prezzi e volumi (futures COMEX e ETF)
    yahoo("GC=F", "1d", "max", "yahoo_gc_futures_daily.csv")
    yahoo("GC=F", "1h", "730d", "yahoo_gc_futures_1h.csv")
    yahoo("GC=F", "15m", "60d", "yahoo_gc_futures_15m.csv")
    yahoo("GC=F", "5m", "60d", "yahoo_gc_futures_5m.csv")
    yahoo("SI=F", "1d", "max", "yahoo_silver_futures_daily.csv")
    yahoo("GLD", "1d", "max", "yahoo_gld_daily.csv")
    yahoo("IAU", "1d", "max", "yahoo_iau_daily.csv")

    # Correlati macro
    yahoo("DX-Y.NYB", "1d", "max", "yahoo_dollar_index_daily.csv")
    yahoo("^TNX", "1d", "max", "yahoo_us10y_yield_daily.csv")
    yahoo("^GVZ", "1d", "max", "yahoo_gvz_gold_vol_daily.csv")

    # FRED: tassi reali, dollaro, inflazione attesa
    for s in ("DFII10", "DGS10", "T10YIE", "DTWEXBGS"):
        fred(s)

    # Spot XAU/USD (Yahoo)
    yahoo("XAUUSD=X", "1d", "max", "yahoo_xauusd_spot_daily.csv")
    yahoo("XAUUSD=X", "1h", "730d", "yahoo_xauusd_spot_1h.csv")

    # COT: posizioni dei trader sui futures oro, ultimi anni
    cftc_gold(range(2018, now.year + 1))
    cftc_corrente()

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "LEGGIMI.txt"), "w", encoding="utf-8") as f:
        f.write(f"Download del {now}\n\n" + "\n".join(status) + "\n")
    print("\n".join(status))


if __name__ == "__main__":
    main()
