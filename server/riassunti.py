"""
Indice di riassunti (Chat Offline): il modello legge TUTTO il fascicolo, a gruppi di pagine, e ne scrive un riassunto
per sezione, poi per documento, poi per l'intero fascicolo. Ogni riassunto riporta le pagine di origine «(pag. N)».
Serve alle domande su insiemi ampi (riassunti, panoramiche). È lungo: parte solo su richiesta dell'utente, mostra
avanzamento e tempo rimanente, si può interrompere e riprende da dove era arrivato (un punto di ripristino dopo
ogni sezione).
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime

from server import jobs, runtime, store

FILE = "riassunti.json"
MAX_SEZIONE = 9000        # caratteri di testo per ogni lettura del modello (~3.500 token)
MIN_SEZIONE = 250         # sezioni quasi vuote (pagine bianche, copertine) si saltano

REGOLE = """Regole: usa SOLO il testo fornito, nessuna conoscenza esterna, nessuna ipotesi. Copia esattamente date, importi,
nomi e codici. Mantieni i riferimenti di pagina nella forma (pag. N). Italiano, elenco puntato, nessuna introduzione.
Prospetti di bilancio: ogni voce ha due numeri in colonna, PRIMA l'esercizio del bilancio e POI quello precedente;
non scambiare gli anni e indica sempre l'anno a cui si riferisce ogni importo."""

P_SEZIONE = ("Riassumi il testo seguente, tratto da un documento, in 4-8 punti che riportino i fatti principali "
             "(soggetti, atti, date, importi, decisioni, esiti) e per ogni punto la pagina da cui proviene, nella forma "
             "(pag. N). Le pagine sono indicate dalle righe «[Pag. N]». Se il testo è solo intestazioni, indici o moduli "
             "senza fatti, scrivi «- nessun fatto rilevante».\n" + REGOLE)
P_DOCUMENTO = ("Unisci i riassunti seguenti, tutti dello stesso documento e in ordine, in un unico riassunto del documento "
               "di 8-14 punti: di che cosa tratta, soggetti, fatti e date principali, importi, esiti. Conserva i riferimenti "
               "(pag. N) e non ripetere punti uguali.\n" + REGOLE)
P_FASCICOLO = ("Unisci i riassunti dei documenti seguenti in un quadro generale del fascicolo di 8-12 punti: che cosa "
               "contiene ciascun documento, i soggetti e i fatti principali che li collegano. Dopo ogni punto indica il "
               "documento di origine tra parentesi quadre, es. [BIlanci Finres.pdf], e conserva le pagine (pag. N).\n" + REGOLE)


def _pulisci(t: str) -> str:
    t = re.sub(r"-\n(?=[a-zà-ÿ])", "", t or "")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", t)).strip()


def sezioni_documento(fid: str, doc: dict) -> list[dict]:
    """Gruppi consecutivi di pagine, fino a MAX_SEZIONE caratteri ciascuno."""
    out, cur, n = [], [], 0
    for p in store.load_pages(fid, doc["id"]):
        t = _pulisci(p.get("text", ""))
        if not t:
            continue
        blocco = f"[Pag. {p.get('n')}]\n{t[:MAX_SEZIONE]}"
        if cur and n + len(blocco) > MAX_SEZIONE:
            out.append(cur)
            cur, n = [], 0
        cur.append((p.get("n"), blocco))
        n += len(blocco)
    if cur:
        out.append(cur)
    return [{"doc": doc["id"], "nome": doc["nome"], "da": s[0][0], "a": s[-1][0],
             "testo": "\n\n".join(b for _, b in s)} for s in out]


def _chiedi(model: str, istruzione: str, testo: str, max_token: int = 700) -> str:
    r = runtime.client().chat(
        model=model, stream=False, **runtime.chat_extra(model),
        messages=[{"role": "system", "content": istruzione}, {"role": "user", "content": testo}],
        options={"temperature": 0.0, "num_ctx": runtime.context_budget(model), "num_predict": max_token})
    m = getattr(r, "message", None) or r["message"]
    return ((getattr(m, "content", None) if not isinstance(m, dict) else m.get("content", "")) or "").strip()


def _riduci(model: str, istruzione: str, pezzi: list[str], limite: int) -> str:
    """Riassume più riassunti insieme; se non stanno in una lettura li unisce prima a gruppi."""
    while True:
        unito = "\n\n".join(pezzi)
        if len(unito) <= limite or len(pezzi) <= 1:
            return _chiedi(model, istruzione, unito[:limite * 2], 900)
        gruppi, cur, n = [], [], 0
        for p in pezzi:
            if cur and n + len(p) > limite:
                gruppi.append(cur)
                cur, n = [], 0
            cur.append(p)
            n += len(p)
        gruppi.append(cur)
        pezzi = [_chiedi(model, istruzione, "\n\n".join(g), 900) for g in gruppi]


def costruisci(job_id: str, fid: str, model: str, doc_ids: list[str] | None = None):
    t0 = time.time()
    docs = [d for d in store.list_docs(fid) if d.get("indicizzato") and (not doc_ids or d["id"] in doc_ids)]
    jobs.progress(job_id, 0.0, "Preparo le sezioni…")
    sez = [s for d in docs for s in sezioni_documento(fid, d)]
    dati = store.load_json(fid, FILE, {})
    if dati.get("modello") != model:
        dati = {}
    fatte = dati.get("sezioni", {})
    visti, da_fare = set(), []
    for s in sez:
        h = hashlib.sha1(re.sub(r"\W+", "", s["testo"].lower())[:4000].encode()).hexdigest()[:12]
        s["chiave"] = f"{s['doc']}:{s['da']}:{h}"
        if len(s["testo"]) < MIN_SEZIONE or h in visti:      # vuote o identiche a una già letta (visure ripetute)
            continue
        visti.add(h)
        da_fare.append(s)
    totale = len(da_fare)
    gia = sum(1 for s in da_fare if s["chiave"] in fatte)
    if gia:
        jobs.log(job_id, f"Riprendo da dove ero arrivato: {gia} sezioni su {totale} già riassunte")
    n = gia
    for s in da_fare:
        if s["chiave"] in fatte:
            continue
        if jobs.is_cancelled(job_id):
            jobs.log(job_id, f"Interrotto: {n} sezioni su {totale} salvate, si potrà riprendere", "warning")
            return
        jobs.progress(job_id, n / max(1, totale) * 0.9, f"{s['nome']} · pagine {s['da']}–{s['a']} ({n + 1} di {totale})")
        try:
            testo = _chiedi(model, P_SEZIONE, s["testo"], 600)
        except Exception as e:
            jobs.log(job_id, f"✗ {s['nome']} pag. {s['da']}–{s['a']}: {e}", "error")
            continue
        fatte[s["chiave"]] = {"doc": s["doc"], "nome": s["nome"], "da": s["da"], "a": s["a"], "testo": testo}
        n += 1
        store.save_json(fid, FILE, {"modello": model, "completo": False, "sezioni": fatte})   # punto di ripristino

    jobs.progress(job_id, 0.92, "Riassumo ogni documento…")
    per_doc, limite = {}, int((runtime.context_budget(model) - 1800) * 2.6 * 0.7)
    for d in docs:
        pezzi = [f"(pagine {v['da']}–{v['a']})\n{v['testo']}" for v in fatte.values()
                 if v["doc"] == d["id"] and "nessun fatto rilevante" not in v["testo"].lower()[:60]]
        if not pezzi or jobs.is_cancelled(job_id):
            continue
        try:
            per_doc[d["id"]] = {"nome": d["nome"], "testo": _riduci(model, P_DOCUMENTO, pezzi, limite)}
        except Exception as e:
            jobs.log(job_id, f"✗ riassunto di {d['nome']}: {e}", "error")
    jobs.progress(job_id, 0.97, "Quadro generale del fascicolo…")
    panoramica = ""
    if per_doc and not jobs.is_cancelled(job_id):
        try:
            panoramica = _riduci(model, P_FASCICOLO, [f"[{v['nome']}]\n{v['testo']}" for v in per_doc.values()], limite)
        except Exception as e:
            jobs.log(job_id, f"✗ quadro generale: {e}", "error")
    store.save_json(fid, FILE, {"modello": model, "completo": True, "costruito": datetime.now().isoformat(timespec="seconds"),
                                "sezioni": fatte, "documenti": per_doc, "fascicolo": panoramica})
    minuti = round((time.time() - t0) / 60, 1)
    if not gia:     # solo costruzioni complete, senza riprese: la misura della velocità è affidabile
        from server import analisi
        analisi.registra_velocita(model, int(sum(len(s['testo']) for s in da_fare) / analisi.CAR_PER_TOKEN), time.time() - t0)
    jobs.log(job_id, f"✓ Indice di riassunti pronto: {totale} sezioni, {len(per_doc)} documenti, {minuti} min".replace(".", ","), "success")
    jobs.progress(job_id, 1.0, f"Pronto · {totale} sezioni")
    jobs.emit(job_id, {"type": "done"})


def stato(fid: str) -> dict:
    d = store.load_json(fid, FILE, None)
    if not d:
        return {"presente": False}
    return {"presente": True, "completo": bool(d.get("completo")), "modello": d.get("modello", ""),
            "sezioni": len(d.get("sezioni", {})), "costruito": d.get("costruito", "")}


# ── Uso nelle risposte ────────────────────────────────────────────────────────

def fonti_da_riassunti(fid: str, query: str, chiavi: dict, doc_ids: list[str] | None, budget_chars: int) -> list[dict]:
    """Per le domande su insiemi ampi: quadro generale + riassunti di documento (o delle sezioni più pertinenti
    se la domanda nomina soggetti), come passaggi citabili. Vuoto se l'indice non è completo."""
    d = store.load_json(fid, FILE, None)
    if not d or not d.get("completo"):
        return []
    docs = {x["id"]: x for x in store.list_docs(fid)}
    out, usati = [], 0

    def aggiungi(doc, pagina, label, testo, cid):
        nonlocal usati
        if doc not in docs or (out and usati + len(testo) > budget_chars):
            return
        usati += len(testo) + 80
        out.append({"chunk_id": cid, "_ids": [cid], "doc_id": doc, "documento": docs[doc]["nome"], "pagina": pagina,
                    "label": label, "testo": testo, "score": 1.0, "pertinenza": 0.0, "ha_pdf": bool(docs[doc].get("pdf"))})

    sez = list(d.get("sezioni", {}).values())
    pert = []
    for v in sez:
        if doc_ids and v["doc"] not in doc_ids:
            continue
        low = v["testo"].lower()
        sc = sum(w for k, w in chiavi.items() if k in low)
        if sc > 0:
            pert.append((sc, v))
    if pert:                                  # la domanda nomina soggetti: le sezioni che ne parlano, in ordine di documento
        pert.sort(key=lambda x: -x[0])
        scelte = sorted((v for _, v in pert[:12]), key=lambda v: (v["nome"], v["da"]))
        for v in scelte:
            aggiungi(v["doc"], v["da"], f"Pagine {v['da']}–{v['a']} (riassunto)", v["testo"], f"rs-{v['doc']}-{v['da']}")
    else:
        for doc_id, v in (d.get("documenti") or {}).items():
            if not doc_ids or doc_id in doc_ids:
                aggiungi(doc_id, 1, "Riassunto del documento", v["testo"], f"rd-{doc_id}")
    return out
