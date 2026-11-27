"""
Analisi preliminare del fascicolo (Chat Offline): quanto è grande, quanta parte ne legge il modello a ogni
risposta e quanto tempo servirebbe per costruire l'indice di riassunti (lettura completa del modello).
Non usa il modello: solo conteggi e le velocità misurate sul Mac (calibrate a ogni risposta).
"""
from __future__ import annotations

from server import runtime, store

CAR_PER_TOKEN = 2.6          # stessa stima usata dal resto dell'app (italiano)
PASSAGGI_PER_RISPOSTA = 6    # k massimo in search.answer_job
CHUNK_CHARS = 1100
# Velocità complessiva (token di documento elaborati al secondo) della costruzione dell'indice di riassunti, che include
# lettura e scrittura dei riassunti. Misurata su Mac M1 Pro 16 GB (novembre 2026): Gemma 4 = 20.336 token in 323 s.
# Bonsai non è stato misurato su un indice: valore dedotto dal rapporto dei tempi di risposta (circa 3 volte più lento).
# Dopo ogni indice costruito il valore si aggiorna con la misura reale.
VELOCITA_INIZIALI = {"gemma4": 63.0, "bonsai": 21.0}


def _chiave(model: str) -> str:
    return "bonsai" if "bonsai" in model else "gemma4" if "gemma" in model else model


def velocita(model: str) -> float:
    misure = store.app_state().get("velocita_indice", {})
    return float(misure.get(_chiave(model)) or VELOCITA_INIZIALI.get(_chiave(model), 40.0))


def registra_velocita(model: str, token: int, secondi: float):
    """Aggiorna la velocità dopo un indice costruito per intero (solo se abbastanza lungo da essere affidabile)."""
    if token < 8000 or secondi <= 0:
        return
    misure = dict(store.app_state().get("velocita_indice", {}))
    k, v = _chiave(model), token / secondi
    misure[k] = round(0.5 * misure[k] + 0.5 * v, 1) if k in misure else round(v, 1)
    store.set_app_state(velocita_indice=misure)


def _durata(secondi: float) -> str:
    m = int(round(secondi / 60))
    if m < 1:
        return "meno di un minuto"
    if m < 90:
        return f"circa {m} minuti"
    h = secondi / 3600
    return f"circa {h:.1f} ore".replace(".", ",")


def analizza(fid: str, doc_ids: list[str] | None = None) -> dict:
    docs = [d for d in store.list_docs(fid) if d.get("indicizzato") and (not doc_ids or d["id"] in doc_ids)]
    pagine = sum(d.get("pagine", 0) for d in docs)
    caratteri = sum(d.get("caratteri", 0) for d in docs)
    token = int(caratteri / CAR_PER_TOKEN)
    letti = PASSAGGI_PER_RISPOSTA * CHUNK_CHARS
    copertura = min(1.0, letti / caratteri) if caratteri else 1.0
    stime = {}
    for m in runtime.MODEL_CATALOG:
        sec = token / velocita(m["id"])
        stime[m["id"]] = {"label": m["label"], "secondi": round(sec), "testo": _durata(sec)}
    # fasce: per il modello predefinito
    sec_predef = stime[runtime.DEFAULT_MODEL]["secondi"] if runtime.DEFAULT_MODEL in stime else 0
    if not caratteri:
        fascia = "vuoto"
    elif copertura >= 0.25:
        fascia = "piccolo"       # il modello legge una parte rilevante: indice facoltativo e rapido
    elif sec_predef <= 90 * 60:
        fascia = "medio"
    else:
        fascia = "grande"
    return {"documenti": len(docs), "pagine": pagine, "caratteri": caratteri, "token": token,
            "copertura": round(copertura, 4), "fascia": fascia, "stime_indice": stime}
