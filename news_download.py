# ==========================================
# DOWNLOAD CALENDARIO NOTIZIE USA AD ALTO IMPATTO, STORICO (eseguito su GitHub Actions)
# ==========================================
# Fonti gratuite:
#  - FRED API (chiave gratuita nel secret FRED_API_KEY): date di pubblicazione di CPI, NFP, PPI, PCE, GDP, Retail Sales.
#    Orario assunto: 08:30 ora di New York (convertito in UTC con l'ora legale).
#  - FOMC: NON incluso. Le date vanno fornite a mano (decisione alle 14:00 New York).
# Limiti noti:
#  - Gli orari sono quelli standard di pubblicazione, non l'orario reale registrato.
#  - Gli ID FRED dei rilasci vengono verificati a runtime: il nome reale e' scritto in LEGGIMI.txt.
#  - Il calendario Forex Factory del bot resta la fonte per il live: questo file serve solo al test.

import io
import os
import datetime as dt
from zoneinfo import ZoneInfo

import pandas as pd
import requests

OUT = "data"
TIMEOUT = 60
START = dt.date(2023, 1, 1)
END = dt.date(dt.date.today().year + 1, 12, 31)
NY = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (compatible; calendario-download/1.0)"}

# ID rilascio FRED -> etichetta attesa (verificata a runtime, il nome reale va in LEGGIMI)
RELEASES = {
    10: "CPI",
    50: "NFP",
    46: "PPI",
    54: "PCE",
    53: "GDP",
    9: "Retail Sales",
}
MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|December")
status = []


def to_utc(day, hour, minute):
    local = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)
    return local.astimezone(dt.timezone.utc)


def fred_release_name(key, rid):
    r = requests.get("https://api.stlouisfed.org/fred/release",
                     params={"release_id": rid, "api_key": key, "file_type": "json"},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()["releases"][0]["name"]


def fred_releases(key):
    rows = []
    for rid, atteso in RELEASES.items():
        try:
            nome = fred_release_name(key, rid)
            r = requests.get("https://api.stlouisfed.org/fred/release/dates",
                             params={"release_id": rid, "api_key": key, "file_type": "json",
                                     "include_release_dates_with_no_data": "true",
                                     "realtime_start": START.isoformat(), "realtime_end": END.isoformat(),
                                     "sort_order": "asc", "limit": 10000},
                             headers=UA, timeout=TIMEOUT)
            r.raise_for_status()
            date = [x["date"] for x in r.json()["release_dates"]]
            n = 0
            for s in sorted(set(date)):
                d = dt.date.fromisoformat(s)
                if START <= d <= END:
                    rows.append({"utc_time": to_utc(d, 8, 30).isoformat(), "date_ny": d.isoformat(),
                                 "time_ny": "08:30", "event": nome, "label_atteso": atteso,
                                 "impact": "High", "source": f"FRED release {rid}"})
                    n += 1
            status.append(f"OK      FRED {rid} '{nome}' (atteso {atteso}): {n} date")
        except Exception as e:
            status.append(f"ERRORE  FRED {rid} ({atteso}): {type(e).__name__} (dettagli nascosti: possono contenere la chiave)")
    return rows


def main():
    now = dt.date.today()
    rows = []
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        rows += fred_releases(key)
    else:
        status.append("ERRORE  FRED: secret FRED_API_KEY mancante (crealo gratis su fred.stlouisfed.org)")
    status.append("INFO    FOMC: non incluso (scraping Fed non affidabile; date da fornire a mano)")

    os.makedirs(OUT, exist_ok=True)
    if rows:
        df = pd.DataFrame(rows).sort_values("utc_time").reset_index(drop=True)
        df.to_csv(os.path.join(OUT, "calendario_news_usa_high.csv"), index=False)
        status.append(f"OK      calendario_news_usa_high.csv: {len(df)} eventi")
    else:
        status.append("ERRORE  nessun evento scaricato")
    with open(os.path.join(OUT, "LEGGIMI.txt"), "w", encoding="utf-8") as f:
        f.write(f"Download del {now}\n\n" + "\n".join(status) + "\n")
    print("\n".join(status))


if __name__ == "__main__":
    main()
