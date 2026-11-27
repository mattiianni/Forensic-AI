"""
Area Ricerca: indice ibrido (FTS5 per parole esatte + embedding per significato)
e risposte del modello locale vincolate ai soli documenti del fascicolo, con citazioni.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time

import numpy as np

from server import jobs, runtime, store

CHUNK_CHARS = 1100
CHUNK_OVERLAP = 180
EMBED_BATCH = 24
SOGLIA_SIM = 0.12      # distanza massima (coseno) dal passaggio più pertinente

_cache: dict[str, tuple[float, np.ndarray, list[int]]] = {}
_cache_lock = threading.Lock()


# ── Database ──────────────────────────────────────────────────────────────────

def _db(fid: str) -> sqlite3.Connection:
    path = store.fdir(fid) / "index.sqlite"
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY, doc_id TEXT, page INTEGER, label TEXT, text TEXT, emb BLOB);
        CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            text, content='chunks', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
        CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
            INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END;
        CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
            INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES('delete', old.id, old.text); END;
    """)
    return con


def _invalidate(fid: str):
    with _cache_lock:
        _cache.pop(fid, None)


# ── Indicizzazione ────────────────────────────────────────────────────────────

def _ricomponi(text: str) -> str:
    """Parole spezzate a fine riga negli atti (OCR): «DI-\nLETTANTISTICA» → «DILETTANTISTICA», «Regi- stro» → «Registro»."""
    text = re.sub(r"(?<=[a-zà-ÿ])-[ \t]*\n[ \t]*(?=[a-zà-ÿ])", "", text)
    text = re.sub(r"(?<=[A-ZÀ-Þ])-[ \t]*\n[ \t]*(?=[A-ZÀ-Þ])", "", text)
    return re.sub(r"(?<=[a-zà-ÿ]{2})- (?=[a-zà-ÿ]{2})", "", text)     # «Regi- stro» già su una riga


def _split(text: str) -> list[str]:
    text = _ricomponi(text)
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= CHUNK_CHARS:
        return [text] if text else []
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):  # taglia su fine frase/paragrafo se possibile
            cut = max(text.rfind("\n", start + CHUNK_CHARS // 2, end), text.rfind(". ", start + CHUNK_CHARS // 2, end))
            if cut > start:
                end = cut + 1
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return [c for c in out if c]


def embed_available() -> bool:
    return any(m.startswith(runtime.EMBED_MODEL) for m in runtime.installed_models())


def _embed(texts: list[str], query: bool = False) -> np.ndarray:
    prefix = "task: search result | query: " if query else "title: none | text: "
    resp = runtime.client().embed(model=runtime.EMBED_MODEL, input=[prefix + t for t in texts])
    vecs = np.asarray(getattr(resp, "embeddings", None) or resp["embeddings"], dtype=np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.maximum(norms, 1e-9)


# ── Soggetto del brano: la società a cui si riferisce (dal codice fiscale) ──────
# Visure e bilanci di società diverse si somigliano («Amministratore Unico …», «Capitale sociale …»):
# senza il nome della società un brano è ambiguo per la ricerca e per il modello.
_CF = re.compile(r"(?:C\.F\.|Codice\s+fiscale(?:\s+e\s+n\.iscr\.\s+al\s+Registro\s+Imprese)?)[:\s]*(\d{11})", re.I)
_NOME_CF = re.compile(r"([A-Z][A-Z0-9&'’.\-\" ]{3,80}?(?:S\.?P\.?A\.?|S\.?R\.?L\.?|SOCIETA'[A-Z' ]{0,60}|S\.S\.D\.?[A-Z. ]{0,10}))"
                      r"\s*\n?\s*(?:C\.F\.|Codice fiscale)[:\s]*(\d{11})")
SOGGETTO = re.compile(r"^⟦[^⟧]*⟧\n?")


def mappa_codici_fiscali(fid: str) -> dict[str, str]:
    """Codice fiscale → ragione sociale, ricavati da tutti i documenti del fascicolo (visure, bilanci, atti)."""
    import collections
    nomi: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for d in store.list_docs(fid):
        for p in store.load_pages(fid, d["id"]):
            for m in _NOME_CF.finditer(p.get("text", "")):
                nomi[m.group(2)][re.sub(r"\s+", " ", m.group(1)).strip(' "-')] += 1
    return {cf: c.most_common(1)[0][0] for cf, c in nomi.items()}


# Timbri ufficiali del Registro Imprese (in fondo o in testa a ogni pagina): sono l'unica fonte affidabile
# del soggetto. Nei testi narrativi (relazioni, memorie) il primo codice fiscale citato NON è il soggetto.
_TIMBRI = [
    # visure: «estratto dal Registro Imprese in data 03/11/2026 \n FINRES S.P.A. \n Codice Fiscale 05891320482»
    re.compile(r"estratto dal Registro Imprese in data [\d/]+\s*\n\s*([^\n]{3,90}?(?:\n[^\n]{3,60}?)?)\s*\n\s*Codice\s+Fiscale:?\s*(\d{11})", re.I),
    # bilanci depositati: «Bilancio aggiornato al 31/12/2025 \n FINRES S.P.A. \n Codice fiscale: 05891320482»
    re.compile(r"Bilancio aggiornato al [\d/]+\s*\n\s*([^\n]{3,90}?(?:\n[^\n]{3,60}?)?)\s*\n\s*Codice\s+fiscale:?\s*(\d{11})", re.I),
    # atti registrati: «ID: 223618160 \n 06/11/2026 \n MANELLI IMPRESA SPA»
    re.compile(r"^\s*ID:\s*\d+\s*\n\s*\d{2}/\d{2}/\d{4}\s*\n\s*([A-Z][^\n]{2,90}?(?:S\.?P\.?A\.?|S\.?R\.?L\.?|SOCIETA'[^\n]*))\s*$()",
               re.M),
]


def soggetti_pagine(pages: list[dict], cfmap: dict[str, str]) -> list[str | None]:
    """Per ogni pagina, la società indicata dal timbro ufficiale del Registro Imprese (None se non c'è)."""
    inverso = {re.sub(r"\W", "", v.upper()): k for k, v in cfmap.items()}
    out = []
    for p in pages:
        t = p.get("text", "")
        sogg = None
        for rx in _TIMBRI:
            m = rx.search(t)
            if m:
                nome = re.sub(r"\s+", " ", m.group(1)).strip(' "-')
                cf = m.group(2) or inverso.get(re.sub(r"\W", "", nome.upper()), "")
                nome = cfmap.get(cf, nome)          # ragione sociale pulita, se il codice fiscale è noto
                sogg = f"{nome} · C.F. {cf}" if cf else nome
                break
        out.append(sogg)
    return out


def index_document(fid: str, doc_id: str, job_id: str | None = None, base: float = 0.0, weight: float = 1.0):
    pages = store.load_pages(fid, doc_id)
    try:
        soggetti = soggetti_pagine(pages, mappa_codici_fiscali(fid))
    except Exception:
        soggetti = [None] * len(pages)
    rows = []
    for pg, sogg in zip(pages, soggetti):
        for chunk in _split(pg.get("text", "")):
            if sogg:
                chunk = f"⟦{sogg}⟧\n{chunk}"
            rows.append((doc_id, pg.get("n", 0), pg.get("label", ""), chunk))
    con = _db(fid)
    with con:
        con.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        ids = []
        for r in rows:
            cur = con.execute("INSERT INTO chunks(doc_id, page, label, text) VALUES (?,?,?,?)", r)
            ids.append(cur.lastrowid)
    semantic = False
    stato_prima = (store.doc(fid, doc_id) or {}).get("stato")
    if rows:
        store.update_doc(fid, doc_id, stato="indicizzazione", progresso=0.0,
                         messaggio=f"Indicizzazione · 0/{len(rows)} passaggi")
    if rows and embed_available():
        semantic = True
        for i in range(0, len(rows), EMBED_BATCH):
            if job_id and jobs.is_cancelled(job_id):
                break
            batch = rows[i:i + EMBED_BATCH]
            try:
                vecs = _embed([r[3] for r in batch])
            except Exception:
                semantic = False
                break
            with con:
                for cid, v in zip(ids[i:i + EMBED_BATCH], vecs):
                    con.execute("UPDATE chunks SET emb=? WHERE id=?", (v.tobytes(), cid))
            fatto = min(1.0, (i + len(batch)) / len(rows))
            if job_id:
                jobs.progress(job_id, base + weight * fatto,
                              f"Indicizzazione semantica · {i + len(batch)}/{len(rows)} passaggi")
            if (i // EMBED_BATCH) % 4 == 0 or fatto >= 1.0:   # barra del documento nella barra laterale
                store.update_doc(fid, doc_id, progresso=round(fatto, 3),
                                 messaggio=f"Indicizzazione · {i + len(batch)}/{len(rows)} passaggi")
    con.close()
    _invalidate(fid)
    fine = {"stato": "pronto"} if stato_prima in (None, "pronto", "indicizzazione") else {}
    store.update_doc(fid, doc_id, indicizzato=True, passaggi=len(rows), semantico=semantic, progresso=None, **fine)


def remove_document(fid: str, doc_id: str):
    try:
        con = _db(fid)
        with con:
            con.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        con.close()
    except Exception:
        pass
    _invalidate(fid)


# ── Ricerca ibrida ────────────────────────────────────────────────────────────

def _matrix(fid: str, con) -> tuple[np.ndarray, list[int]]:
    path = store.fdir(fid) / "index.sqlite"
    mtime = path.stat().st_mtime if path.exists() else 0
    with _cache_lock:
        hit = _cache.get(fid)
        if hit and hit[0] == mtime:
            return hit[1], hit[2]
    ids, vecs = [], []
    for cid, blob in con.execute("SELECT id, emb FROM chunks WHERE emb IS NOT NULL"):
        ids.append(cid)
        vecs.append(np.frombuffer(blob, dtype=np.float32))
    mat = np.vstack(vecs) if vecs else np.zeros((0, 1), dtype=np.float32)
    with _cache_lock:
        _cache[fid] = (mtime, mat, ids)
    return mat, ids


_STOP = set("""il lo la i gli le un uno una di a da in con su per tra fra e o ma se che chi cosa come quando
dove quale quali quanto quanti del dello della dei degli delle al allo alla ai agli alle dal dallo dalla dai
dagli dalle nel nello nella nei negli nelle sul sullo sulla sui sugli sulle è sono ha hanno c'è ci vi non più
anche questo questa quello quella essere stato stata documento documenti fascicolo dimmi trova cerca elenca""".split())


def _stem(t: str) -> str | None:
    """Radice grezza per l'italiano: «acquisito» → acquis* trova acquisizione, acquisto, acquisire…"""
    if len(t) < 6 or re.search(r"\d", t):
        return None
    return t[:max(5, len(t) - 3)]


def _fts_query(q: str) -> str:
    tokens = [t for t in re.findall(r"[\wÀ-ÿ'.\-/]+", q.lower()) if len(t) > 1 and t not in _STOP]
    terms: list[str] = []
    for t in tokens[:40]:
        t = t.strip(".-/'")
        if not t:
            continue
        for term in ('"' + t.replace('"', "") + '"', (f'"{_stem(t)}"*' if _stem(t) else None)):
            if term and term not in terms:
                terms.append(term)
    return " OR ".join(terms)


_vocab_cache: dict[str, tuple[float, set, dict]] = {}


def _vocab(fid: str, con) -> tuple[set, dict]:
    """Parole presenti nell'indice (per correggere nomi scritti male: «mannelli» → «manelli»)."""
    path = store.fdir(fid) / "index.sqlite"
    mtime = path.stat().st_mtime if path.exists() else 0
    hit = _vocab_cache.get(fid)
    if hit and hit[0] == mtime:
        return hit[1], hit[2]
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vocab USING fts5vocab(chunks_fts, 'row')")
    words = {t for (t,) in con.execute("SELECT term FROM chunks_vocab WHERE length(term) >= 4")}
    by_len: dict[int, list[str]] = {}
    for w in words:
        if not re.search(r"\d", w):
            by_len.setdefault(len(w), []).append(w)
    _vocab_cache[fid] = (mtime, words, by_len)
    return words, by_len


def correggi(fid: str, testo: str) -> dict[str, str]:
    """Parole della domanda assenti dai documenti → parola dei documenti più simile (errori di battitura)."""
    import difflib
    import unicodedata
    con = _db(fid)
    try:
        words, by_len = _vocab(fid, con)
    finally:
        con.close()
    out = {}
    for t in re.findall(r"[\wÀ-ÿ]+", testo.lower()):
        if len(t) < 5 or t in _STOP or re.search(r"\d", t):
            continue
        norm = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
        if norm in words or t in words:
            continue
        cand = [w for L in range(len(norm) - 2, len(norm) + 3) for w in by_len.get(L, [])]
        m = difflib.get_close_matches(norm, cand, n=1, cutoff=0.8)
        if m:
            out[t] = m[0]
    return out


_DOMANDA = set("""qual quando quale quali quanto quanti quanta quante perché perche come dove chi cosa sono stato stata
stati state viene vengono risulta risultano citati citate citato citata elenca elencali elencami dimmi indica
indicami spiega riporta riportano documenti atti fascicolo informazioni successo succede avviene avvenuto""".split())


# Concetti con cui l'utente chiede → voci con cui li scrivono visure camerali, verbali di assemblea e bilanci
# (verificate sui documenti reali: CCIAA, atti registrati, bilanci e note integrative). «radice$» = parola esatta.
_SINONIMI = [
    # proprietà e quote (visura: «elenco soci», «titolare», «trasferimento di quote», «girata»)
    (("acquis", "acquist", "compr", "rilev", "subentr"), ["cessione di quote", "trasferimento ed altre operazioni su quote",
                                                       "socio unico", "costituita", "conferimento per costituzione",
                                                       "girata", "partecipazione", "incrementi per acquisizioni"]),
    (("vend", "cedut", "cede", "alien"), ["cessione", "corrispettivo", "cedente", "cessionario", "prezzo"]),
    (("socio$", "soci$", "propriet", "titolar", "possied", "detien", "quota", "quote$"),
     ["elenco soci", "comunicazione elenco soci", "socio unico", "titolare", "tipo di diritto: proprieta'",
      "quote", "valore nominale", "girata", "intestazione fiduciaria", "fiducianti"]),
    (("controll", "partecip", "holding", "gruppo$"), ["partecipazioni", "imprese controllate", "socio unico",
                                                      "direzione e coordinamento", "bilancio consolidato"]),
    # cariche (visura: «cariche», «nomina», «revoca», «procuratore»; verbali: «presidente», «segretario»)
    (("amministr", "dirig", "vertic", "ceo", "guida", "gestit", "rappresent"),
     ["amministratore unico", "amministratore delegato", "consiglio di amministrazione", "consigliere",
      "consigliere delegato", "rappresentante dell'impresa", "nomina carica", "durata in carica",
      "sistema di amministrazione adottato"]),
    (("presiden",), ["presidente del consiglio di amministrazione", "presidente", "nomina", "presieduta"]),
    (("procur", "delega", "firma"), ["procuratore", "procuratore speciale", "institore", "procure", "poteri attribuiti", "firma sociale",
                               "delega poteri"]),
    (("sindac", "revisor", "collegio"), ["collegio sindacale", "sindaco effettivo", "sindaco supplente",
                                                     "revisore legale", "societa' di revisione"]),
    (("nomin", "revoc", "dimess", "dimission", "cessat", "carica", "cariche"),
     ["nomina carica e/o qualifica", "cessazione dalla carica", "conferma nella carica", "revoca",
      "dimissioni", "variazione organi sociali", "durata in carica", "cariche cessate"]),
    # assemblee e delibere (verbali)
    (("assemble", "delib", "verbal", "riunion", "decis"), ["assemblea ordinaria", "assemblea straordinaria",
                                                           "ordine del giorno", "delibera", "verbale", "approva"]),
    (("capitale",), ["capitale sociale", "deliberato", "sottoscritto", "versato", "aumento di capitale",
                    "variazione del capitale", "versamento del capitale", "capitale e strumenti finanziari"]),
    (("aument", "ricapitaliz", "ripian", "copert"), ["aumento di capitale", "versamento", "ripianamento delle perdite",
                                                     "sovrapprezzo", "riduzione del capitale"]),
    # bilancio (stato patrimoniale, conto economico, nota integrativa)
    (("fattur", "ricav", "incass", "vendit"), ["ricavi delle vendite e delle prestazioni", "totale valore della produzione",
                                              "valore della produzione", "altri ricavi e proventi"]),
    (("utile", "util$", "guadagn", "risultat", "perdit", "perso$", "persa$", "persi$", "rosso"),
     ["utile (perdita) dell'esercizio", "risultato d'esercizio", "perdita dell'esercizio", "patrimonio netto",
      "utili (perdite) portati a nuovo", "differenza tra valore e costi della produzione"]),
    (("patrimon", "netto"), ["patrimonio netto", "capitale sociale", "riserve", "utili (perdite) portati a nuovo"]),
    (("debit", "esposiz", "dovut"), ["debiti verso banche", "debiti verso fornitori", "debiti tributari", "totale debiti",
                                     "debiti verso istituti di previdenza", "debiti verso imprese controllate",
                                     "esigibili entro l'esercizio successivo", "esigibili oltre l'esercizio successivo",
                                     "finanziamento chirografario", "debiti verso altri finanziatori"]),
    (("credit",), ["crediti verso clienti", "crediti verso imprese controllate", "crediti tributari",
                   "crediti verso controllanti"]),
    (("liquid", "cassa", "banca", "conto corrent", "disponib"), ["disponibilita' liquide", "depositi bancari",
                                                               "debiti verso banche"]),
    (("costi$", "costo$", "spes", "spend"), ["costi della produzione", "costi per servizi", "costi per il personale"]),
    (("dipendent", "personal", "lavorator", "stipend"), ["costi per il personale", "trattamento di fine rapporto",
                                                        "dati sull'occupazione", "addetti", "dipendenti",
                                                        "salari e stipendi"]),
    (("immobil", "beni$", "terren", "fabbricat", "villa", "casa"), ["immobilizzazioni materiali", "terreni e fabbricati",
                                                                  "rimanenze", "compravendita di fabbricato",
                                                                  "locazione non finanziaria di fabbricato",
                                                                  "contratto preliminare", "compravendita di terreno"]),
    (("garanz", "fideiuss", "impegn", "coobblig"), ["fideiussioni", "garanzie prestate", "impegni",
                                                    "passivita' potenziali", "lettera di patronage",
                                                    "lettera di garanzia",
                                                    "accordi non risultanti dallo stato patrimoniale"]),
    (("pagat", "pagament", "bonific", "soldi$", "denar", "versat", "versament", "finanziam", "prestit"),
     ["bonifico", "versamento", "finanziamento soci", "versamenti in conto capitale", "importo"]),
    (("tass", "impost", "fisc", "erari", "tribut"), ["debiti tributari", "imposte sul reddito", "rateizzazione",
                                                    "agenzia delle entrate"]),
    # anagrafica (visura)
    (("nasc", "fond", "costitu", "nata", "nato", "iscri"), ["costituita", "atto costitutivo", "estremi di costituzione",
                                                           "data di iscrizione", "notaio"]),
    (("sede", "indirizz", "dove$", "ubicat"), ["indirizzo sede legale", "sede legale", "unita' locale", "apertura unita' locale",
                                                            "sede secondaria", "trasferimento della sede"]),
    (("attivit", "oggetto", "settor", "occup", "fa$"), ["oggetto sociale", "attivita' prevalente", "codice ateco",
                                                        "attivita' esercitata", "settore di attivita' prevalente"]),
    (("fusion", "scission", "incorpor", "trasform"), ["fusione", "scissione", "incorporazione", "trasformazione",
                                                      "progetto di fusione", "progetto di scissione"]),
    (("fallim", "crisi", "insolv", "concord", "liquidaz"), ["composizione negoziata", "procedura concorsuale",
                                                           "misure protettive", "liquidazione", "scioglimento"]),
    (("notai", "atto$", "rogit"), ["notaio", "repertorio", "raccolta", "atto pubblico",
                                    "scrittura privata autenticata"]),
    (("pec", "email", "mail", "posta", "contatt"), ["domicilio digitale/pec", "posta elettronica certificata"]),
    (("rating", "rischi", "affidabil", "solvib", "default"), ["probability of default", "credit limit", "rating"]),
    (("revision", "revisor"), ["relazione del revisore indipendente", "relazione unitaria del collegio sindacale"]),
    (("tribunal", "giudic", "cancelleri", "opposizion", "ricors", "sentenz", "decreto", "contenzios", "causa$"),
     ["tribunale", "cancelleria", "certifica", "iscritta a ruolo", "opposizione", "ricorso", "decreto"]),
    (("dopo$", "success", "evento", "fatti$"), ["fatti di rilievo avvenuti dopo la chiusura dell'esercizio"]),
]


def espansioni(testo: str, massimo: int = 8) -> list[str]:
    """Voci degli atti collegate ai concetti della domanda (le prime di ogni gruppo sono le più specifiche)."""
    parole = re.findall(r"[a-zà-ÿ]+", testo.lower())
    gruppi = [esp for radici, esp in _SINONIMI
              if any((p == r[:-1]) if r.endswith("$") else p.startswith(r) for p in parole for r in radici)]
    out: list[str] = []
    for livello in range(max((len(g) for g in gruppi), default=0)):      # un termine per gruppo a giro
        for g in gruppi:
            if livello < len(g) and g[livello] not in out:
                out.append(g[livello])
    return out[:massimo]


def parole_assenti(fid: str, testo: str) -> list[str]:
    """Parole significative della domanda che non compaiono in nessun documento del fascicolo."""
    import unicodedata
    con = _db(fid)
    try:
        words, _ = _vocab(fid, con)
    finally:
        con.close()
    out = []
    for t in re.findall(r"[\wÀ-ÿ]+", testo.lower()):
        if len(t) < 4 or t in _STOP or t in _DOMANDA or re.search(r"\d", t):
            continue
        norm = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
        if norm not in words and t not in words and not any(w.startswith(norm[:max(5, len(norm) - 3)]) for w in words
                                                            if len(norm) >= 6 and w[:3] == norm[:3]):
            if t not in out:
                out.append(t)
    return out


def _nome_proprio(fid: str, parola: str) -> str | None:
    """Se negli atti la parola compare con l'iniziale maiuscola (nome, società, luogo) restituisce quella forma."""
    con = _db(fid)
    try:
        rows = con.execute("SELECT c.text FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                           "WHERE chunks_fts MATCH ? LIMIT 5", (f'"{parola}"',)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    for (t,) in rows:
        m = re.search(r"\b(" + re.escape(parola[0].upper()) + re.escape(parola[1:]) + r")\b", t, re.I)
        if m and m.group(1)[0].isupper():
            return m.group(1)
    return None


def avviso_non_risulta(fid: str, domanda: str, query: str, corr: dict) -> str:
    """Suggerimento mostrato sotto un «non risulta»: forse un nome è scritto in modo diverso negli atti."""
    parti = []
    # solo i nomi propri (Manelli, Finres…): «comprato» → «comportato» non aiuterebbe nessuno
    corr = {a: n for a, b in corr.items() if (n := _nome_proprio(fid, b))}
    if corr:
        parti.append("Forse intendevi: " + ", ".join(f"«{b}» (hai scritto «{a}»)" for a, b in corr.items()) + ".")
    assenti = [w for w in parole_assenti(fid, domanda) if w not in corr]
    if assenti:
        parti.append("Queste parole non compaiono in nessun documento del fascicolo: "
                     + ", ".join(f"«{w}»" for w in assenti) + ".")
    parti.append("Controlla come hai scritto nomi, sigle e date, oppure prova con un sinonimo "
                 "(es. «cessione di quote» invece di «acquisizione»).")
    return " ".join(parti)


def correggi_nomi_risposta(fid: str, testo: str) -> str:
    """
    Il modello a volte storpia un nome proprio («Humaniva» per «Humanativa»): ogni parola con l'iniziale maiuscola
    che non esiste in nessun documento viene sostituita dal nome proprio quasi identico presente negli atti.
    """
    import difflib
    con = _db(fid)
    try:
        words, by_len = _vocab(fid, con)
    finally:
        con.close()
    def sost(m):
        w = m.group(0)
        low = w.lower()
        if len(low) < 5 or low in words:
            return w
        cand = [x for L in range(len(low) - 3, len(low) + 4) for x in by_len.get(L, [])]
        best = difflib.get_close_matches(low, cand, n=1, cutoff=0.85)
        if not best:
            return w
        forma = _nome_proprio(fid, best[0])
        return forma if forma else w
    return re.sub(r"\b[A-ZÀ-Ö][a-zà-ÿ]{3,}\b", sost, testo)


def _unisci(a: str, b: str) -> str:
    """Unisce due passaggi consecutivi della stessa pagina togliendo la sovrapposizione."""
    b = SOGGETTO.sub("", b)
    for n in range(min(len(a), len(b), CHUNK_OVERLAP + 120), 15, -1):
        if a.endswith(b[:n]):
            return a + b[n:]
    return a + "\n" + b


def search(fid: str, query: str, k: int = 10, doc_ids: list[str] | None = None, per_doc: int = 5,
           termini: list[str] | None = None, min_k: int = 3) -> list[dict]:
    """
    Ricerca ibrida: parole (FTS5, anche per radice) + significato (embedding), fuse con RRF.
    Il numero di passaggi è variabile: si tengono solo quelli davvero vicini al migliore,
    e i passaggi consecutivi della stessa pagina vengono uniti in uno solo.
    """
    con = _db(fid)
    scores: dict[int, float] = {}
    fts_rank: dict[int, int] = {}
    sims_by_id: dict[int, float] = {}
    RRF = 60.0

    # nomi scritti male: aggiungo la forma presente nei documenti
    corr = correggi(fid, query + " " + " ".join(termini or []))
    # (le forme corrette si aggiungono, non sostituiscono: «soldi» non deve diventare «soli»)
    query_sem = query + (" " + " ".join(corr.values()) if corr else "")
    esp = espansioni(query + " " + " ".join(termini or []))
    fq = _fts_query(query_sem + " " + " ".join(termini or []) + " " + " ".join(corr.values()))
    if fq:
        try:
            rows = con.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 80", (fq,)).fetchall()
            for rank, (cid,) in enumerate(rows):
                fts_rank[cid] = rank
                scores[cid] = scores.get(cid, 0) + 1.0 / (RRF + rank)
        except sqlite3.OperationalError:
            pass

    # sinonimi/diciture degli atti: lista a parte con peso minore, per non coprire le parole della domanda
    if esp:
        try:
            q_esp = " OR ".join('"' + e.replace('"', "") + '"' for e in esp)
            rows = con.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 60",
                               (q_esp,)).fetchall()
            for rank, (cid,) in enumerate(rows):
                scores[cid] = scores.get(cid, 0) + 0.6 / (RRF + rank)
        except sqlite3.OperationalError:
            pass

    # domande sulla situazione attuale: le pagine di riepilogo delle visure descrivono lo stato in vigore
    if re.search(r"\b(oggi|attual\w*|ora|adesso|in carica|corrente|vigente|presente)\b", query, re.I):
        try:
            q_att = ('("dati anagrafici" OR "impresa in cifre" OR "elenco amministratori" OR "amministratori" '
                     'OR "indirizzo sede legale" OR "capitale sociale")')
            ent_att = [e for e in (corr.get(w.lower(), w.lower()) for w in
                                   re.findall(r"\b[A-ZÀ-Ö][\wÀ-ÿ'’]{2,}", query)) if e not in _STOP and e not in _DOMANDA]
            if ent_att:
                q_att = " AND ".join(f'"{e}"' for e in ent_att[:3]) + " AND " + q_att
            rows = con.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 30",
                               (q_att,)).fetchall()
            for rank, (cid,) in enumerate(rows):
                scores[cid] = scores.get(cid, 0) + 1.0 / (RRF + rank)
        except sqlite3.OperationalError:
            pass

    # nomi propri della domanda (società, persone, luoghi): i brani che li contengono TUTTI pesano di più.
    # Senza questo, i sinonimi generici («cessione», «quote»…) scavalcano il brano con «Finres» e «Alpha».
    vocab, _ = _vocab(fid, con)
    entita: list[str] = []
    for tok in re.findall(r"\b[A-ZÀ-Ö][\wÀ-ÿ'’.]*[\wÀ-ÿ]", query + " " + " ".join(termini or [])):
        low = tok.lower().strip(".'’")
        if low in _STOP or low in _DOMANDA or len(low) < 3:
            continue
        forma = corr.get(low, low)
        if forma in vocab and forma not in entita:
            entita.append(forma)
    if entita:
        try:
            q_ent = " AND ".join(f'"{e}"' for e in entita[:5])
            rows = con.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 60",
                               (q_ent,)).fetchall()
            # conta solo se i nomi sono selettivi: in un fascicolo su «Finres» quel nome è ovunque
            if len(rows) > 25:
                rows = []
            for rank, (cid,) in enumerate(rows):
                fts_rank[cid] = min(fts_rank.get(cid, 999), rank)
                scores[cid] = scores.get(cid, 0) + 1.5 / (RRF + rank)
        except sqlite3.OperationalError:
            pass

    mat, ids = _matrix(fid, con)
    if len(ids) and embed_available():
        try:
            # due interrogazioni per significato: la domanda, e nomi + sinonimi con cui gli atti scrivono il fatto
            q2 = " ".join([e.capitalize() for e in entita] + (termini or []) + esp)
            vecs = _embed([query_sem] + ([q2] if q2.strip() else []), query=True)
            sims = mat @ vecs[0]
            sims_by_id = {ids[i]: float(sims[i]) for i in range(len(ids))}
            for peso, v in zip((1.2, 1.0), vecs):
                s_ = sims if peso == 1.2 else mat @ v
                for rank, idx in enumerate(np.argsort(-s_)[:80]):
                    cid = ids[int(idx)]
                    scores[cid] = scores.get(cid, 0) + peso / (RRF + rank)
                    sims_by_id[cid] = max(sims_by_id.get(cid, 0.0), float(s_[idx]))
        except Exception:
            pass

    ordered = sorted(scores.items(), key=lambda kv: -kv[1])
    best_sim = max((sims_by_id.get(c, 0.0) for c, _ in ordered[:10]), default=0.0)
    docs = {d["id"]: d for d in store.list_docs(fid)}
    out: list[dict] = []
    count: dict[str, int] = {}
    for cid, sc in ordered:
        if len(out) >= k:
            break
        row = con.execute("SELECT doc_id, page, label, text FROM chunks WHERE id=?", (cid,)).fetchone()
        if not row:
            continue
        doc_id, page, label, text = row
        if doc_ids and doc_id not in doc_ids:
            continue
        if doc_id not in docs:
            continue
        # soglia di pertinenza: oltre i primi min_k, solo passaggi vicini al migliore o forti per parole chiave
        if len(out) >= min_k and sims_by_id:
            sim = sims_by_id.get(cid, 0.0)
            if sim < best_sim - SOGLIA_SIM and fts_rank.get(cid, 999) > 4:
                continue
        # passaggio consecutivo di uno già scelto (stessa pagina): unisci invece di sprecare un posto
        vicino = next((f for f in out if f["doc_id"] == doc_id and f["pagina"] == page
                       and (cid - 1 in f["_ids"] or cid + 1 in f["_ids"]) and len(f["_ids"]) < 3), None)
        if vicino:
            if cid > max(vicino["_ids"]):
                vicino["testo"] = _unisci(vicino["testo"], text)
            else:
                vicino["testo"] = _unisci(text, vicino["testo"])
            vicino["_ids"].append(cid)
            continue
        if count.get(doc_id, 0) >= per_doc:
            continue
        count[doc_id] = count.get(doc_id, 0) + 1
        out.append({"chunk_id": cid, "_ids": [cid], "doc_id": doc_id, "documento": docs[doc_id]["nome"], "pagina": page,
                    "label": label or f"Pag. {page}", "testo": text, "score": round(sc, 5),
                    "pertinenza": round(sims_by_id.get(cid, 0.0), 3),
                    "ha_pdf": bool(docs[doc_id].get("pdf"))})
    # i primi passaggi si allargano al brano adiacente della stessa pagina: un fatto spesso continua lì
    for f in out[:4]:
        if len(f["_ids"]) >= 3:
            continue
        for vicino_id in (max(f["_ids"]) + 1, min(f["_ids"]) - 1):
            if any(vicino_id in g["_ids"] for g in out):
                continue
            row = con.execute("SELECT doc_id, page, text FROM chunks WHERE id=?", (vicino_id,)).fetchone()
            if not row or row[0] != f["doc_id"] or row[1] != f["pagina"]:
                continue
            if vicino_id > max(f["_ids"]):
                f["testo"] = _unisci(f["testo"], row[2])
            else:
                f["testo"] = _unisci(row[2], f["testo"])
            f["_ids"].append(vicino_id)
            break
    con.close()
    for f in out:
        f.pop("_ids", None)
    return out


# ── Risposta con citazioni ────────────────────────────────────────────────────

SYSTEM = """Sei un motore di ricerca documentale. Il tuo unico compito è rispondere alla DOMANDA usando
SOLO i PASSAGGI forniti, estratti dai documenti caricati dall'utente.

Alcuni passaggi iniziano con ⟦SOCIETÀ · C.F. …⟧: è la società del timbro del Registro Imprese su quella pagina
(visura, bilancio o atto di quella società). Usala per non confondere società diverse, che nelle visure e nei
bilanci si somigliano molto; il testo del passaggio può comunque citare anche altre società.

Come lavori:
1. Leggi TUTTI i passaggi prima di rispondere e individua quelli che riguardano davvero i soggetti e il fatto chiesti.
2. Rispondi esattamente a ciò che è chiesto. Se la domanda chiede «quando», la risposta inizia con la data.
3. Le parole della domanda spesso non coincidono con quelle degli atti. Se i passaggi contengono fatti che
   rispondono NELLA SOSTANZA, riportali: NON rispondere «non risulta» solo perché manca la parola esatta.
   Esempio: per «quando X ha acquisito Y» riporta costituzione, conferimenti, cessioni o trasferimenti di quote
   e la data da cui X risulta socio di Y, in ordine cronologico, precisando che un atto chiamato «acquisizione»
   non risulta. Usa però solo i fatti che riguardano proprio X e Y, mai quelli di altre società.
4. Ogni data, importo, nome o codice va copiato esattamente dal passaggio in cui è riferito a QUEL fatto:
   non attribuire mai una data o un importo a un fatto diverso da quello a cui il passaggio lo collega.
5. Nessuna conoscenza esterna, supposizione, analisi, valutazione, consiglio o conclusione: solo fatti.
6. Incrocia i documenti: se il dato compare in più passaggi riportalo con tutte le fonti; se i documenti
   riportano valori diversi sullo stesso punto, indica entrambi con le rispettive fonti.
7. Dopo OGNI dato indica tra parentesi quadre il numero del passaggio da cui proviene, es. [1] oppure [2][4].
8. Le risposte precedenti della conversazione possono essere sbagliate o incomplete: verifica sempre sui passaggi
   e, se l'utente corregge o precisa la domanda, rispondi alla domanda precisata.
9. Solo se nessun passaggio contiene fatti pertinenti rispondi: "Nei documenti caricati non risulta …".
10. Italiano, testo semplice, breve e preciso: frasi dirette o elenco puntato. Niente titoli, introduzioni,
    riepiloghi o formule di cortesia.
11. Se la domanda chiede la situazione attuale («oggi», «attuale», «attualmente», «ora», «in carica»), riporta il
    dato più recente indicando la data di riferimento di ciascuna fonte (data di estrazione della visura, data
    dell'atto o del bilancio); i valori più vecchi vanno indicati come precedenti, non come attuali.
12. Prospetti di bilancio: ogni voce riporta due numeri in colonna, PRIMA l'esercizio del bilancio (l'anno di
    «Bilancio aggiornato al …» / «al 31-12-AAAA») e POI l'esercizio precedente. Esempio: nel bilancio al 31/12/2025
    «Totale debiti tributari 42.223.251 33.252.644» significa 2025 = 42.223.251 e 2024 = 33.252.644.
    Per ogni anno usa il bilancio di quell'anno (prima colonna); non attribuire la seconda colonna all'anno corrente.
"""

SYSTEM_CHAT = """Sei l'assistente di una chat offline, come un assistente conversazionale online, con una regola
assoluta: ti basi ESCLUSIVAMENTE sui PASSAGGI forniti, estratti dai documenti caricati dall'utente. Le tue conoscenze
generali non sono una fonte: mai usarle per aggiungere fatti, nomi, date, importi, norme o spiegazioni che non
compaiono nei passaggi.

Cosa puoi fare, sempre a partire dai passaggi: rispondere a domande, riassumere, spiegare, confrontare documenti e
dati, segnalare discrepanze, ricostruire cronologie, elencare, calcolare somme o differenze di numeri presenti nei
passaggi (mostrando il calcolo), analizzare e trarre conclusioni motivate, scrivere testi (sintesi, bozze, schemi)
costruiti sui contenuti dei documenti. Conversi in modo naturale e tieni conto della conversazione precedente.

Regole:
1. Leggi TUTTI i passaggi e usa solo quelli che riguardano davvero i soggetti e il fatto chiesti. Alcuni iniziano con
   ⟦SOCIETÀ · C.F. …⟧: è la società del timbro del Registro Imprese su quella pagina; usala per non confondere
   società diverse.
2. Ogni dato (data, importo, nome, codice, citazione) va copiato esattamente dal passaggio in cui è riferito a QUEL
   fatto; non attribuire mai un dato a un fatto diverso. Dopo OGNI dato indica tra parentesi quadre il numero del
   passaggio, es. [1] oppure [2][4].
3. Distingui sempre ciò che è scritto nei documenti da ciò che ne deduci: le deduzioni e le analisi vanno introdotte
   in modo esplicito («Dai documenti si deduce che…», «Questo suggerisce…») e devono poggiare su dati citati. Se la
   conclusione è solo plausibile e non dimostrata, dillo.
4. Se i documenti riportano valori diversi sullo stesso punto, indica entrambi con le rispettive fonti.
5. Se i passaggi non bastano per rispondere, o solo in parte, dillo chiaramente («Nei documenti caricati non risulta
   …») e indica che cosa manca; non riempire il vuoto con conoscenze esterne o supposizioni. Le parole della domanda
   spesso non coincidono con quelle degli atti: se i passaggi rispondono nella sostanza, usali.
6. Le risposte precedenti della conversazione possono essere sbagliate: verifica sempre sui passaggi e, se l'utente
   corregge o precisa, rispondi alla domanda precisata. Se l'utente chiede qualcosa che non riguarda i documenti
   (saluti, ringraziamenti, come usare la chat), rispondi brevemente e invitalo a lavorare sui documenti.
7. Situazione attuale («oggi», «attuale», «in carica»): riporta il dato più recente con la data di riferimento di
   ciascuna fonte; i valori più vecchi vanno indicati come precedenti.
8. Prospetti di bilancio: ogni voce riporta due numeri in colonna, PRIMA l'esercizio del bilancio e POI quello
   precedente; usa per ogni anno il bilancio di quell'anno (prima colonna).
9. Italiano chiaro. Puoi usare elenchi e brevi paragrafi; niente formule di cortesia inutili. Sii completo quando
   l'analisi lo richiede, conciso quando basta una riga.
"""

RILETTURA = """La tua risposta precedente diceva che l'informazione non risulta. Rileggi con attenzione i PASSAGGI:
alcuni contengono i nomi citati nella domanda. Se un passaggio riporta fatti che rispondono alla domanda NELLA
SOSTANZA, anche con parole diverse (es. costituzione, conferimento o socio unico per «acquisizione»; soci e quote
all'atto costitutivo per «soci alla costituzione»), riportali con il riferimento [n]. Se davvero nessun passaggio
risponde, ripeti soltanto: "Nei documenti caricati non risulta …". Stesse regole di prima."""

RIFORMULA = """Ricevi una conversazione e l'ultima domanda dell'utente su un fascicolo di documenti.
1. Riscrivi l'ultima domanda come domanda autonoma e completa: sostituisci pronomi e riferimenti impliciti
   («l'ha», «lei», «quella società», «e invece…») con i nomi a cui si riferiscono nella conversazione,
   e tieni conto delle correzioni dell'utente («non ti ho chiesto X, ti ho chiesto Y» → la domanda è Y).
   NON aggiungere nomi di battesimo, date, ipotesi o dettagli che non compaiono nella conversazione:
   se la domanda è già autonoma, ricopiala quasi identica.
2. Elenca da 3 a 8 termini di ricerca: nomi propri, sigle, codici, e i termini giuridico-amministrativi
   con cui il fatto può essere scritto negli atti (es. acquisizione → cessione di quote, trasferimento di
   partecipazioni, conferimento, socio unico; presidente → presidente del consiglio di amministrazione).
Glossario delle diciture usate negli atti (usale nei termini quando pertinenti):
- visure camerali: «elenco soci», «trasferimento ed altre operazioni su quote», «socio unico», «nomina carica e/o
  qualifica», «cessazione dalla carica», «conferma nella carica», «poteri attribuiti», «procuratore speciale»,
  «institore», «durata in carica», «estremi di costituzione», «capitale sociale deliberato/sottoscritto/versato»,
  «indirizzo sede legale», «unità locale», «domicilio digitale/PEC», «attività prevalente», «codice ATECO»,
  «collegio sindacale», «revisore legale», «scissione», «fusione», «compravendita di fabbricato»;
- verbali di assemblea: «assemblea ordinaria/straordinaria», «ordine del giorno», «delibera», «presidente»,
  «segretario», «aumento di capitale», «ripianamento delle perdite», «approvazione del bilancio»;
- bilanci: «valore della produzione», «ricavi delle vendite e delle prestazioni», «utile (perdita) dell'esercizio»,
  «patrimonio netto», «debiti verso banche», «debiti tributari», «disponibilità liquide», «immobilizzazioni»,
  «partecipazioni», «nota integrativa», «relazione sulla gestione», «lettera di patronage», «dati sull'occupazione».
Rispondi SOLO con JSON: {"domanda": "...", "termini": ["...", "..."]}"""


def _senza_citazioni(t: str) -> str:
    return re.sub(r"\s*\((?:File [^()]*)\)", "", t or "").strip()


def riformula(storia: list[dict], domanda: str, model: str) -> tuple[str, list[str]]:
    """Domanda autonoma + termini di ricerca (risolve i riferimenti alle domande precedenti)."""
    turni = []
    for m in storia[-6:]:
        chi = "Utente" if m["role"] == "user" else "Risposta"
        turni.append(f"{chi}: {_senza_citazioni(m['content'])[:500]}")
    prompt = ("CONVERSAZIONE:\n" + ("\n".join(turni) if turni else "(nessuna)") +
              f"\n\nULTIMA DOMANDA: {domanda}")
    try:
        r = runtime.client().chat(model=model, format="json", stream=False, **runtime.chat_extra(model),
                                  messages=[{"role": "system", "content": RIFORMULA}, {"role": "user", "content": prompt}],
                                  options={"temperature": 0.0, "num_ctx": 4096, "num_predict": 220})
        msg = getattr(r, "message", None) or r["message"]
        data = json.loads(getattr(msg, "content", None) if not isinstance(msg, dict) else msg["content"])
        q = str(data.get("domanda") or "").strip() or domanda
        termini = [str(t).strip() for t in (data.get("termini") or []) if str(t).strip()][:10]
        return q, termini
    except Exception:
        precedenti = [m["content"] for m in storia if m["role"] == "user"]
        if precedenti and len(domanda.split()) < 7:
            return precedenti[-1] + " " + domanda, []
        return domanda, []


def riferimento(f: dict) -> str:
    """«File X, pagina N» (o foglio/sezione per i dati strutturati)."""
    label = f.get("label") or f"Pag. {f.get('pagina')}"
    if label.startswith("Pag. "):
        luogo = f"pagina {label[5:]}"
    elif label.startswith("Foglio"):
        luogo = "foglio " + label[7:]
    else:
        luogo = label[0].lower() + label[1:]
    return f"File {f['documento']}, {luogo}"


def cita(testo: str, fonti: list[dict]) -> str:
    """Sostituisce [1][3] con (File …, pagina …; File …, pagina …)."""
    def sost(m):
        nums = [int(n) for n in re.findall(r"\d+", m.group(0))]
        refs = []
        for n in nums:
            if 1 <= n <= len(fonti):
                r = riferimento(fonti[n - 1])
                if r not in refs:
                    refs.append(r)
        return f" ({'; '.join(refs)})" if refs else ""
    out = re.sub(r"\s*(?:\[\s*\d+(?:\s*[,;]\s*\d+)*\s*\])+", sost, testo)
    return re.sub(r" +([.,;:])", r"\1", out)


# ── Citazioni testuali: le frasi esatte del documento che sorreggono la risposta ──

_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-ZÀ-ÖØ-Þ“«\"])")


def _frasi(testo: str) -> list[str]:
    t = re.sub(r"⟦[^⟧]*⟧", " ", testo or "")
    t = re.sub(r"\s+", " ", t).strip()
    return [f.strip() for f in _SENT_SPLIT.split(t) if len(f.strip()) > 2]


def _gettoni(testo: str) -> dict[str, float]:
    """Parole significative con un peso: date, numeri e importi pesano di più, poi i nomi propri."""
    out: dict[str, float] = {}
    for tok in re.findall(r"\d[\d./,\-]*\d|\d|[A-Za-zÀ-ÿ’']+", testo):
        low = tok.lower().strip("’'")
        if re.search(r"\d", tok):
            w = 3.0 if len(tok) >= 4 else 1.5
        elif tok[:1].isupper() and len(tok) > 2:
            w = 2.0
        elif len(low) > 3 and low not in _STOP:
            w = 1.0
        else:
            continue
        key = low if re.search(r"\d", tok) else (low[:max(5, len(low) - 3)] if len(low) >= 6 else low)
        out[key] = max(out.get(key, 0), w)
    return out


def _accorcia(frase: str, chiavi: dict[str, float], maxc: int = 420) -> str:
    if len(frase) <= maxc:
        return frase
    low = frase.lower()
    pos = [low.find(k) for k in chiavi if low.find(k) >= 0]
    centro = (min(pos) + max(pos)) // 2 if pos else 0
    a = max(0, centro - maxc // 2)
    b = min(len(frase), a + maxc)
    a = max(0, b - maxc)
    return ("…" if a > 0 else "") + frase[a:b].strip() + ("…" if b < len(frase) else "")


def estrai_citazioni(grezzo: str, fonti: list[dict]) -> list[dict]:
    """
    Per ogni frase della risposta che cita [n], cerca nel passaggio n la frase (o le due frasi consecutive)
    che condivide più date, importi, nomi e parole: è la citazione letterale da mostrare tra virgolette.
    Restituisce una voce per fonte citata, nell'ordine di prima citazione, con tutte le frasi pertinenti.
    """
    per_fonte: dict[int, list[str]] = {}
    ordine: list[int] = []
    # ogni «affermazione» è il testo tra un gruppo di riferimenti [n] e il precedente
    grezzo = grezzo or ""
    prec = 0
    affermazioni = []
    for m in re.finditer(r"(?:\s*\[\s*\d+(?:\s*[,;]\s*\d+)*\s*\])+", grezzo):
        nums = [int(n) for n in re.findall(r"\d+", m.group(0))]
        affermazioni.append((grezzo[prec:m.start()], nums))
        prec = m.end()
    for frase, nums in affermazioni:
        frase = re.split(r"\n\s*[-•*]\s*|\n{2,}", frase)[-1]   # solo la voce corrente di un elenco
        chiavi = _gettoni(frase)
        if not chiavi:
            continue
        for n in dict.fromkeys(nums):
            if not 1 <= n <= len(fonti):
                continue
            frasi = _frasi(fonti[n - 1]["testo"])
            migliore, punti = None, 0.0
            for i, fr in enumerate(frasi):
                for blocco in ([fr], frasi[i:i + 2]):
                    testo = " ".join(blocco)
                    g = _gettoni(testo)
                    sc = sum(w for k, w in chiavi.items() if k in g)
                    sc -= 1.5 * (len(blocco) - 1)   # due frasi solo se aggiungono davvero dati
                    if sc > punti:
                        migliore, punti = testo, sc
            if not migliore or punti < 2.0:
                continue
            q = _accorcia(migliore, chiavi)
            lista = per_fonte.setdefault(n, [])
            if n not in ordine:
                ordine.append(n)
            if not any(q in x or x in q for x in lista):
                lista.append(q)
    out = []
    for n in ordine:
        f = fonti[n - 1]
        out.append({"n": n, "doc_id": f["doc_id"], "documento": f["documento"], "pagina": f["pagina"],
                    "label": f["label"], "riferimento": riferimento(f), "citazioni": per_fonte[n]})
    return out


_NON_RISULTA = re.compile(r"\bnon (?:risulta|risultano|è presente|sono presenti|contengono|ho trovato)", re.I)


def _nomi_in_passaggi(testo: str, fonti: list[dict]) -> bool:
    """Almeno un nome proprio della domanda compare nei passaggi recuperati."""
    nomi = {t.lower() for t in re.findall(r"\b[A-ZÀ-Ö][\wÀ-ÿ'’]{2,}", testo)} - _STOP - _DOMANDA
    corpo = " ".join(f["testo"].lower() for f in fonti)
    return any(n in corpo for n in nomi)


def _history(fid: str) -> list[dict]:
    return store.load_json(fid, "ricerca.json", {"messaggi": []}).get("messaggi", [])


def history(fid: str) -> list[dict]:
    return _history(fid)


def clear_history(fid: str):
    store.save_json(fid, "ricerca.json", {"messaggi": []})


# Lunghezza della risposta (scelta dall'utente): istruzione nel prompt + tetto di token generati
LUNGHEZZE = {
    "breve": ("LUNGHEZZA: risposta BREVE, al massimo 4-5 righe (circa 80 parole): solo i dati essenziali con i riferimenti [n], "
              "nessun elenco lungo.", 500),
    "media": ("LUNGHEZZA: risposta di lunghezza MEDIA (circa 150-250 parole): i fatti principali e le conseguenze, "
              "con i riferimenti [n].", 1000),
    "lunga": ("LUNGHEZZA: risposta LUNGA e completa: ricostruzione dettagliata, tutti i fatti pertinenti, "
              "cronologia, conseguenze e punti non documentati, con i riferimenti [n].", 2500),
}
# Ragionamento del modello prima di rispondere: più ragionamento = più precisione ma più tempo.
# (livello Ollama, token extra riservati al pensiero)
RAGIONAMENTI = {"nessuno": (False, 0), "medio": ("medium", 3000), "alto": (True, 6000)}


_CRONOLOGIA = re.compile(r"cronolog|linea del tempo|timeline|sequenza (?:degli |dei )?(?:eventi|fatti)|"
                         r"cos[a']? [eè] successo|ricostruisci|evoluzion|si [eè] evolut|nel tempo|passo passo", re.I)


_RIASSUNTO = re.compile(r"riassum|sintesi|sintetizz|panoramica|quadro generale|visione d'insieme|in generale|"
                        r"di (?:cosa|che cosa) (?:trattano|parlano|si tratta)|cosa contengono|descrivi", re.I)


def fonti_da_eventi(fid: str, query: str, termini: list[str] | None, doc_ids: list[str] | None, budget_chars: int) -> list[dict]:
    """Per le domande di cronologia: gli eventi con data pertinenti (indice server/eventi.py), raggruppati per pagina
    e ordinati per data, al posto dei brani trovati dalla ricerca. Vuoto se l'indice non c'è o non trova nulla."""
    d = store.load_json(fid, "eventi.json", None)
    if not d or not d.get("eventi"):
        return []
    chiavi = _gettoni(query + " " + " ".join(termini or []))
    chiavi = {k: w for k, w in chiavi.items() if not re.search(r"\d", k)}     # le date della domanda non contano come nomi
    if not chiavi:
        return []
    punteggi = []
    for e in d["eventi"]:
        if doc_ids and e["doc"] not in doc_ids:
            continue
        low = e["t"].lower()
        sc = sum(w for k, w in chiavi.items() if k in low)
        if sc > 0:
            punteggi.append((sc, e))
    if not punteggi:
        return []
    migliore = max(sc for sc, _ in punteggi)
    scelti = [(sc, e) for sc, e in punteggi if sc >= 0.5 * migliore]
    pagine: dict[tuple, dict] = {}
    for sc, e in scelti:
        g = pagine.setdefault((e["doc"], e["p"]), {"sc": 0.0, "ev": [], "l": e.get("l") or f"Pag. {e['p']}"})
        g["sc"] += sc
        g["ev"].append(e)
    docs = {x["id"]: x for x in store.list_docs(fid)}
    tenute, usati = [], 0
    for (doc, p), g in sorted(pagine.items(), key=lambda kv: -kv[1]["sc"]):
        if doc not in docs:
            continue
        righe = [f"• {e['d'][8:10]}/{e['d'][5:7]}/{e['d'][:4]} — {e['t']}" for e in sorted(g["ev"], key=lambda x: x["d"])]
        testo = "\n".join(righe)
        if tenute and usati + len(testo) > budget_chars:
            break
        usati += len(testo) + 80
        cid = f"ev-{doc}-{p}"
        tenute.append({"chunk_id": cid, "_ids": [cid], "doc_id": doc, "documento": docs[doc]["nome"], "pagina": p,
                       "label": g["l"], "testo": testo, "score": round(g["sc"], 3), "pertinenza": 0.0,
                       "ha_pdf": bool(docs[doc].get("pdf")), "_data": min(e["d"] for e in g["ev"])})
    tenute.sort(key=lambda f: f["_data"])        # ordine cronologico: il modello legge i fatti nell'ordine in cui sono avvenuti
    return tenute


def answer_job(job_id: str, fid: str, domanda: str, model: str, doc_ids: list[str] | None, modo: str = "chat",
               lunghezza: str = "media", ragionamento: str = "nessuno"):
    """modo «chat»: conversazione + analisi; «fatti»: solo fatti testuali. In entrambi i casi solo dai documenti.
    lunghezza: breve|media|lunga; ragionamento: nessuno|medio|alto (pensiero del modello, più lento e più accurato)."""
    conversazione = modo != "fatti"
    istr_lung, tetto = LUNGHEZZE.get(lunghezza, LUNGHEZZE["media"])
    think, extra_pensiero = RAGIONAMENTI.get(ragionamento, RAGIONAMENTI["nessuno"])
    t0 = time.time()
    storia = _history(fid)
    jobs.progress(job_id, 0.04, "Interpreto la domanda…")
    query, termini = riformula(storia, domanda, model)
    if jobs.is_cancelled(job_id):
        return
    corr = correggi(fid, query + " " + domanda)   # «mannelli» → «manelli»

    jobs.progress(job_id, 0.12, "Cerco nei documenti…")
    budget_chars = int((runtime.context_budget(model) - 2600) * 2.6)
    k = max(4, min(6, budget_chars // (CHUNK_CHARS * 2)))   # meno testo = lettura più rapida
    nota_fonti = ""
    fonti = search(fid, query, k=k, doc_ids=doc_ids, termini=termini)
    if _CRONOLOGIA.search(domanda + " " + query):
        ev = fonti_da_eventi(fid, query, termini, doc_ids, budget_chars)
        if ev:
            jobs.log(job_id, f"Cronologia: {len(ev)} pagine con eventi datati dall'indice degli eventi")
            fonti = ev
    elif _RIASSUNTO.search(domanda + " " + query):
        from server import riassunti
        chiavi_r = {k: w for k, w in _gettoni(query + " " + " ".join(termini or [])).items() if not re.search(r"\d", k)}
        rs = riassunti.fonti_da_riassunti(fid, query, chiavi_r, doc_ids, budget_chars)
        if rs:
            jobs.log(job_id, f"Riassunto: {len(rs)} riassunti dall'indice di riassunti")
            fonti = rs
            nota_fonti = ("NOTA: questi passaggi sono riassunti già preparati dei documenti; le pagine originali "
                          "sono indicate come (pag. N): riportale quando citi un fatto.\n\n")
    # non superare il contesto del modello: si tengono i passaggi migliori finché c'è spazio
    tenuti, usati = [], 0
    for f in fonti:
        if tenuti and usati + len(f["testo"]) > budget_chars:
            break
        tenuti.append(f)
        usati += len(f["testo"]) + 80
    fonti = tenuti
    jobs.emit(job_id, {"type": "sources", "sources": fonti, "query": query})

    if not fonti:
        testo = "Nei documenti caricati non ho trovato passaggi pertinenti a questa domanda."
        avviso = avviso_non_risulta(fid, domanda, query, correggi(fid, query + " " + domanda))
        jobs.emit(job_id, {"type": "token", "text": testo})
        _save_turn(fid, domanda, testo, [], model, time.time() - t0, avviso=avviso)
        jobs.emit(job_id, {"type": "done", "text": testo, "avviso": avviso, "elapsed": round(time.time() - t0, 1)})
        return

    blocchi = []
    for i, f in enumerate(fonti, start=1):
        blocchi.append(f"[{i}] Documento: «{f['documento']}» — {f['label']}\n{f['testo']}")
    contesto = "\n\n".join(blocchi)

    turni = []
    for m in storia[-(8 if conversazione else 4):]:
        chi = "Utente" if m["role"] == "user" else "Risposta precedente"
        turni.append(f"{chi}: {_senza_citazioni(m['content'])[:(1000 if conversazione else 600)]}")
    conv = ("CONVERSAZIONE PRECEDENTE (solo per capire la domanda; può contenere errori):\n" + "\n".join(turni) + "\n\n") if turni else ""
    precisata = f"\n(Domanda completa: {query})" if query.strip().lower() != domanda.strip().lower() else ""
    if corr:
        precisata += ("\n(Parole della domanda che nei documenti potrebbero essere scritte così: "
                      + ", ".join(f"{a} → {b}" for a, b in corr.items()) + ")")

    messages = [{"role": "system", "content": (SYSTEM_CHAT if conversazione else SYSTEM) + "\n" + istr_lung},
                {"role": "user", "content": f"{conv}{nota_fonti}PASSAGGI DAI DOCUMENTI:\n\n{contesto}\n\nDOMANDA: {domanda}{precisata}"}]

    jobs.progress(job_id, 0.2, f"Il modello legge {len(fonti)} passaggi pertinenti…")
    # il pensiero occupa token e contesto: si riserva spazio in più senza togliere passaggi
    opts = {"temperature": 0.2 if conversazione else 0.0,
            "num_ctx": runtime.context_budget(model) + (4096 if extra_pensiero else 0),
            "num_predict": tetto + extra_pensiero}
    threads = runtime.cpu_threads()
    if threads:
        opts["num_thread"] = threads

    def _genera(pensiero):
        kw = {"think": pensiero} if runtime.chat_extra(model) else {}
        parti_, n_pens, ultimo = [], 0, None
        for chunk in runtime.client().chat(model=model, messages=messages, stream=True, options=opts, **kw):
            if jobs.is_cancelled(job_id):
                break
            ultimo = chunk
            msg = getattr(chunk, "message", None) or chunk.get("message", {})
            get = (lambda k: getattr(msg, k, None)) if not isinstance(msg, dict) else msg.get
            if get("thinking"):
                n_pens += len(get("thinking"))
                # il pensiero non si mostra, ma l'avanzamento sì: l'utente vede che il modello lavora
                jobs.progress(job_id, min(0.85, 0.25 + n_pens / 40000), f"Il modello sta ragionando… ({n_pens // 4} token)")
            frag = get("content")
            if frag:
                parti_.append(frag)
                jobs.emit(job_id, {"type": "token", "text": frag})
        return "".join(parti_).strip()

    try:
        grezzo = _genera(think)
    except Exception as e:      # livello di ragionamento non supportato dal modello → pensiero standard
        if think in (False, True):
            raise
        jobs.log(job_id, f"Livello di ragionamento «{think}» non accettato ({e}): uso il ragionamento standard")
        grezzo = _genera(True)

    # seconda lettura: «non risulta» ma i passaggi contengono i nomi della domanda → il modello rilegge
    if (not jobs.is_cancelled(job_id) and _NON_RISULTA.search(grezzo)
            and _nomi_in_passaggi(query + " " + domanda, fonti)):
        jobs.progress(job_id, 0.9, "Verifica: rileggo i passaggi prima di dire «non risulta»…")
        jobs.log(job_id, "Seconda lettura dei passaggi (risposta iniziale: «non risulta»)")
        bis = messages + [{"role": "assistant", "content": grezzo}, {"role": "user", "content": RILETTURA}]
        r2 = runtime.client().chat(model=model, messages=bis, stream=False, options=opts, **runtime.chat_extra(model))
        m2 = getattr(r2, "message", None) or r2["message"]
        nuovo = (getattr(m2, "content", None) if not isinstance(m2, dict) else m2.get("content", "")) or ""
        if nuovo.strip() and re.search(r"\[\s*\d+", nuovo):     # ha trovato fatti con riferimenti
            grezzo = nuovo.strip()
    grezzo = correggi_nomi_risposta(fid, grezzo)
    testo = cita(grezzo, fonti)
    citazioni = estrai_citazioni(grezzo, fonti)
    avviso = ""
    if re.search(r"\bnon (?:risulta|risultano|è presente|sono presenti|contengono|ho trovato)", testo, re.I):
        avviso = avviso_non_risulta(fid, domanda, query, corr)
    _save_turn(fid, domanda, testo, fonti, model, time.time() - t0, citazioni, avviso)
    jobs.emit(job_id, {"type": "done", "text": testo, "citazioni": citazioni, "avviso": avviso,
                       "elapsed": round(time.time() - t0, 1)})


def _save_turn(fid, domanda, risposta, fonti, model, elapsed, citazioni=None, avviso=""):
    data = store.load_json(fid, "ricerca.json", {"messaggi": []})
    data["messaggi"].append({"role": "user", "content": domanda})
    data["messaggi"].append({"role": "assistant", "content": risposta, "fonti": fonti, "citazioni": citazioni or [], "avviso": avviso,
                             "modello": model, "secondi": round(elapsed, 1)})
    store.save_json(fid, "ricerca.json", data)
