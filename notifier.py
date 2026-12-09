# ==========================================
# NOTIFICHE - SOLO TELEGRAM
# ==========================================

import os
import re

import requests

TIMEOUT = 10

# Tastiera fissa in basso: ogni pulsante invia un comando al bot.
BUTTONS = {
    "✅ Eseguito": "/eseguito",
    "❌ Non eseguito": "/noneseguito",
    "📊 Stato": "/stato",
    "⏸ Pausa": "/pausa",
    "▶️ Riprendi": "/riprendi",
    "🏁 Fatto": "/fatto",
}
_KEYBOARD = {
    "keyboard": [["✅ Eseguito", "❌ Non eseguito"], ["📊 Stato", "⏸ Pausa"], ["▶️ Riprendi", "🏁 Fatto"]],
    "resize_keyboard": True,
    "is_persistent": True,
}
_INLINE_EXEC = {"inline_keyboard": [[{"text": "✅ Eseguito", "callback_data": "/eseguito"},
                                     {"text": "❌ Non eseguito", "callback_data": "/noneseguito"}]]}


def _creds():
    return os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")


def send_notification(message: str) -> bool:
    """Invia un messaggio Telegram in testo semplice. True solo se Telegram conferma."""
    token, chat_id = _creds()
    if not token or not chat_id:
        print("Telegram non configurato (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID).")
        return False
    try:
        # Sui segnali da confermare compare il pulsante "Eseguito" sotto il messaggio.
        markup = _INLINE_EXEC if "/eseguito entro" in message or "premi Eseguito" in message else _KEYBOARD
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "reply_markup": markup},
            timeout=TIMEOUT,
        )
        if not r.ok:
            # Il corpo della risposta Telegram non contiene il token.
            print(f"Telegram ha rifiutato il messaggio: HTTP {r.status_code} {r.text[:200]}")
            return False
        return True
    except requests.RequestException as e:
        # Non stampo l'eccezione completa: l'URL contiene il token.
        print(f"Errore di rete verso Telegram: {type(e).__name__}")
        return False


def fetch_commands(offset: int):
    """Legge i comandi nuovi inviati al bot dal TUO chat id.

    Ritorna (lista_comandi, nuovo_offset). I comandi arrivano in minuscolo,
    es. "/stop", "/riprendi", "/stato". Messaggi di altre chat vengono ignorati.
    """
    token, chat_id = _creds()
    if not token or not chat_id:
        return [], offset
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"offset": offset, "timeout": 0},
            timeout=TIMEOUT,
        )
        if not r.ok:
            return [], offset
        data = r.json()
    except (requests.RequestException, ValueError):
        return [], offset

    commands, new_offset = [], offset
    for upd in data.get("result", []):
        new_offset = max(new_offset, upd["update_id"] + 1)
        cb = upd.get("callback_query")
        if cb:                                   # pulsante sotto il messaggio
            cmsg = cb.get("message") or {}
            if str((cmsg.get("chat") or {}).get("id")) == str(chat_id):
                cdata = (cb.get("data") or "").strip().lower()
                if cdata.startswith("/"):
                    commands.append(cdata)
                try:
                    requests.post(f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                                  json={"callback_query_id": cb.get("id"), "text": "Ricevuto"}, timeout=TIMEOUT)
                except requests.RequestException:
                    pass
            continue
        msg = upd.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != str(chat_id):
            continue
        raw = (msg.get("text") or "").strip()
        text = BUTTONS.get(raw, raw).lower()      # tasti della tastiera fissa -> comando
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@")[0]
            commands.append(cmd + (" " + parts[1] if len(parts) > 1 else ""))   # es. "/prezzo 4402.15"
        elif re.fullmatch(r"\d[\d.,]*", text):
            commands.append("/prezzo " + text)       # un numero scritto da solo = prezzo di ingresso
    return commands, new_offset
