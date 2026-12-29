# ==========================================
# CONFIGURAZIONE GLOBALE - HEDGE XAU/USD (M5)
# ==========================================
# Schema operativo: ogni segnale apre una posizione sul broker "PERDENTE"
# e una speculare (direzione opposta) sul broker "SPECULARE".
#
#   Broker PERDENTE : l'obiettivo e' che tocchi lo SL (-2.000$).
#                     Il TP (+2.000$) e' l'esito da evitare.
#   Broker SPECULARE: conto reale, direzione opposta, lotti = MIRROR_LOT_RATIO x perdente.
#
# Tutti i valori in dollari sono riferiti al lotto indicato qui sotto.

from datetime import datetime, time, timedelta

# --- Mercato e dati (Twelve Data) ---
SYMBOL = "XAU/USD"
TIMEFRAME = "5min"
START_DATE = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d %H:%M:%S")
END_DATE = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

# --- Posizione ---
LOT_SIZE = 1.04
OZ_PER_LOT = 100                          # 1 lotto standard XAU = 100 once
USD_PER_POINT = LOT_SIZE * OZ_PER_LOT     # 104$ per ogni 1.00 di prezzo

# --- Broker SPECULARE (conto reale) ---
MIRROR_LOT = 0.11                        # lotti del broker reale (speculare)
MIRROR_LOT_RATIO = MIRROR_LOT / LOT_SIZE  # ~0.106: usato per i P&L in dollari

# --- Obiettivo giornaliero ---
# Sul conto virtuale serve almeno UNO SL al giorno. Il bot non sa quali segnali
# esegui davvero: continua a inviare finche' non scrivi /fatto su Telegram.

# --- Obiettivo giornaliero in dollari (broker PERDENTE) ---
# Perdita cumulata minima del giorno (somma degli SL toccati). 0 = spento (vale solo "almeno uno SL da SL_USD").
# Con 2.000$ di obiettivo un solo SL da 2.000$ basta. Dopo un TP l'obiettivo sale a 2.200$: se il primo SL non
# chiude la giornata, il bot manda un segnale di COMPLETAMENTO con SL = quanto manca (minimo MIN_COMPLETION_SL_USD).
DAILY_LOSS_TARGET_USD = 2000.0
DAILY_LOSS_TARGET_MULTI_USD = 2200.0   # obiettivo se il giorno non si chiude con un solo trade (es. dopo un TP)
# "netto": l'obiettivo e' il SALDO del giorno, TP compresi. Dopo un TP da +2.000 il segnale successivo ha SL 2.200$
# (tetto MAX_SL_USD): se viene toccato la giornata chiude a circa -2.200$. "lordo": somma dei soli SL toccati (metodo precedente).
DAILY_TARGET_MODE = "netto"
MAX_SL_USD = 2200.0             # SL massimo per segnale: anche dopo un TP lo SL non supera 2.200$
MIN_SL_USD = 2000.0             # SL minimo per segnale: mai sotto 2.000$
MIN_COMPLETION_SL_USD = 300.0   # SL minimo del segnale di completamento (verifica lo "Stops level" di XAUUSD su MT5)

# --- Livelli di rischio (broker PERDENTE) ---
SL_USD = 2000.0           # OBIETTIVO dei segnali: la gamba perdente deve toccare lo SL
TP_USD = 2000.0           # esito da evitare
SLIPPAGE_MAX_USD = 2600.0 # il saldo della giornata non deve mai scendere sotto -2.600 (limite del broker 3.000)

SL_POINTS = SL_USD / USD_PER_POINT                # ~19.23 (2.000$)
TP_POINTS = TP_USD / USD_PER_POINT                # ~19.23 (2.000$)
SLIPPAGE_POINTS = SLIPPAGE_MAX_USD / USD_PER_POINT  # 25.00

# --- Orari (sempre ora italiana, gestisce da solo ora legale/solare) ---
TIMEZONE = "Europe/Rome"
SIGNAL_START = time(6, 0)     # primo segnale inviabile
SIGNAL_END = time(17, 0)      # nessun nuovo segnale da questo orario (allineato a LAST_SIGNAL_TIME)
FORCE_CLOSE = time(21, 45)    # chiusura automatica di tutte le posizioni
LAST_SIGNAL_TIME = time(17, 0)  # ultimo segnale alle 17:00: dopo, SL e TP spesso non vengono toccati prima delle 21:45 (dati reali)

# --- Fasce a liquidita' ridotta ---
# In queste fasce (ora italiana) il mercato e' piu' lento: spesso ne' SL ne' TP vengono toccati.
# Dentro una fascia il bot da un segnale solo se l'ATR e' almeno LOW_LIQUIDITY_ATR_RATIO volte la sua
# mediana degli ultimi 3 giorni (0 = filtro spento). Le fasce giuste vanno scelte con la tabella per ora
# di edge_scan.py, che stampa anche la riga pronta da incollare qui.
# Candidate tipiche dell'oro: 06:00-09:00 (Asia), 12:00-14:00 (pausa pranzo), 18:00-20:00 (sera).
LOW_LIQUIDITY_WINDOWS = []   # ora vuota: dopo LAST_SIGNAL_TIME non ci sono comunque segnali. Esempio: [(time(12, 0), time(14, 0))]
LOW_LIQUIDITY_ATR_RATIO = 1.0

# --- Gestione segnali ---
# UN SOLO TRADE AL GIORNO: il bot propone segnali finche' non scrivi /eseguito su uno di essi.
# Da quel momento, qualunque sia l'esito (SL, TP o chiusura 21:45), nessun altro segnale per quel giorno.
# Se un segnale non viene confermato entro CONFIRM_TIMEOUT_MIN scade e puo' arrivarne un altro
# (fino a MAX_SIGNALS_PER_DAY proposte).
SINGLE_POSITION = True
# Conferma manuale: il bot traccia un segnale (SL/TP, stop del giorno) solo se scrivi /eseguito.
# Se non confermi entro CONFIRM_TIMEOUT_MIN minuti il segnale scade, non conta e puo' arrivarne un altro.
REQUIRE_CONFIRMATION = True
CONFIRM_TIMEOUT_MIN = 30
CONFIRM_REMINDER_MIN = 5       # promemoria se non confermi entro 5 minuti (0 = spento)
CONFIRM_REMINDER2_MIN = 15     # secondo promemoria, se ancora non confermato (0 = spento)
PRICE_REMINDER_MIN = 5         # dopo /eseguito: se non mandi il prezzo reale entro 5 minuti, te lo ricordo (0 = spento)
MORNING_PING_MIN = 5           # messaggio "bot attivo" 5 minuti prima dell'inizio (0 = spento)
STOP_AFTER_EXECUTION = False  # True: dopo il primo segnale eseguito niente altro per quel giorno.
#   False = "riprova dopo un TP": dopo un TP (o chiusura senza esito) puo' arrivare un nuovo segnale; dopo lo SL si ferma.
#   Per i numeri aggiornati vedi il report di backtest_hedge.py (non tarare su un singolo risultato).
# Preset (solo con SINGLE_POSITION = False; con posizione unica valgono i valori sopra) (BASE_RELAX_LEVEL / TARGET / MAX / GAP):
#   qualita' prima  : 0 /  4 /  8 / 20   <- pochi segnali, i migliori per primi
#   piu' tentativi  : 1 /  8 / 20 / 10   (~10 segnali/giorno, ~10 posizioni aperte insieme)
#   massimo         : 1 / 12 / 30 /  5   (~15 segnali/giorno: poco in piu' sui giorni con SL)
BASE_RELAX_LEVEL = 1          # livello sempre attivo: 0 = solo selettivo, 1 = + esteso. Il livello 2 (quota) solo se sei in ritardo o dopo le 11:30
TARGET_SIGNALS_PER_DAY = 2    # il bot allenta i filtri man mano che passa il tempo finche' non arrivano questi segnali
MAX_SIGNALS_PER_DAY = 4       # massimo di segnali al giorno; raggiunto l'obiettivo (saldo <= -2.000$) il bot si ferma
MAX_SIGNALS_SENT_PER_DAY = 4   # tetto di sicurezza: segnali inviati al giorno, annullati con Non eseguito inclusi
STOP_AFTER_TP_STREAK = 2     # dopo questo numero di TP di fila i segnali si fermano per il giorno (0 = spento)
MIN_SIGNAL_GAP_MIN = 10       # distanza minima tra due segnali (evita raffiche sulla stessa mossa)
PACE_DEADLINE_FRAC = 0.6      # il target va raggiunto entro il 60% della finestra (~12:36): piu' tempo per risolversi
QUOTA_FRAC = 0.5              # oltre il 50% della finestra (~11:30), se sei sotto target scatta il livello "quota"
# --- Notizie forti (calendario economico) ---
# Il bot NON puo' sapere in che verso andra' il prezzo dopo una notizia: evita tutte quelle forti.
NEWS_FILTER = True
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"   # calendario settimanale gratuito (Forex Factory)
NEWS_CURRENCIES = ["USD"]         # l'oro e' quotato in dollari: contano le notizie USA
NEWS_IMPACT = ["High"]            # solo impatto alto; aggiungi "Medium" per essere piu' prudente
NEWS_BLOCK_BEFORE_MIN = 60        # nessun nuovo segnale nei 60 minuti prima della notizia
NEWS_BLOCK_AFTER_MIN = 30         # ... e nei 30 minuti dopo
NEWS_ALERT_OPEN_MIN = 20          # se hai una posizione aperta, avviso 20 minuti prima della notizia
NEWS_REFRESH_HOURS = 6            # ogni quanto riscaricare il calendario
NEWS_BLOCK_IF_UNAVAILABLE = False # True: se il calendario non si scarica, niente segnali (piu' sicuro ma il bot puo' restare fermo)

MAX_SIGNAL_AGE_MIN = 10       # scarta il segnale se la candela e' piu' vecchia di cosi'
CANDLES_TO_FETCH = 1500       # candele M5 per esecuzione (~5 giorni): servono a ATR mediano e VWAP
