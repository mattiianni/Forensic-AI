"""
Indice degli eventi (Chat Offline): ogni frase dei documenti che contiene una data, con file e pagina.
Costruzione deterministica (nessun modello): veloce anche su migliaia di pagine. Serve alle domande di
cronologia: il modello riceve gli eventi pertinenti già ordinati per data, non 6 brani a caso.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from server import jobs, store

MESI = {m: i for i, m in enumerate(
    ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
     "settembre", "ottobre", "novembre", "dicembre"], start=1)}

_NUM = re.compile(r"\b(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})\b")
_NUM2 = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2})\b")            # 25.11.25
_TXT = re.compile(r"\b(\d{1,2}|1º)\s+(" + "|".join(MESI) + r")\s+(\d{4})\b", re.I)
_SENT = re.compile(r"(?<=[.!?;])\s+(?=[A-ZÀ-ÖØ-Þ“«\"0-9•*-])")
# date di estrazione/stampa e intestazioni ripetute: non sono eventi
_RUMORE = re.compile(
    r"identificativo e data richiesta|data richiesta|generato automaticamente|archivio ufficiale|"
    r"estratto dal registro imprese in data|data estratto|bilancio aggiornato al|\bpag\.? ?\d+ di \d+|"
    r"^\s*(?:data|dal|al)\s*[:.]?\s*[\d/.\-]+\s*$|tassonomia itcc", re.I)
MAX_PER_PAGE = 30
MAX_CHARS = 420


def _iso(g, y, m, d):
    try:
        d, m, y = int(d), int(m), int(y)
        if y < 100:
            y += 2000 if y <= 40 else 1900
        if not (1900 <= y <= 2100):
            return None
        return datetime(y, m, d).strftime("%Y-%m-%d")
    except Exception:
        return None


def date_in(frase: str) -> list[str]:
    out = []
    for m in _NUM.finditer(frase):
        iso = _iso(None, m.group(3), m.group(2), m.group(1))
        if iso:
            out.append(iso)
    for m in _NUM2.finditer(frase):
        iso = _iso(None, m.group(3), m.group(2), m.group(1))
        if iso:
            out.append(iso)
    for m in _TXT.finditer(frase):
        iso = _iso(None, m.group(3), MESI[m.group(2).lower()], m.group(1).replace("º", ""))
        if iso:
            out.append(iso)
    return list(dict.fromkeys(out))


def eventi_pagina(testo: str) -> list[tuple[str, str]]:
    t = re.sub(r"-\n(?=[a-zà-ÿ])", "", testo or "")          # parole spezzate a fine riga
    t = re.sub(r"[ \t]*\n[ \t]*", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    visti, out = set(), []
    for fr in _SENT.split(t):
        fr = fr.strip()
        if len(fr) < 25 or _RUMORE.search(fr):
            continue
        d = date_in(fr)
        if not d:
            continue
        chiave = re.sub(r"\W+", "", fr.lower())[:90]
        if chiave in visti:
            continue
        visti.add(chiave)
        out.append((d[0], fr[:MAX_CHARS]))
        if len(out) >= MAX_PER_PAGE:
            break
    return out


def costruisci(job_id: str, fid: str, doc_ids: list[str] | None = None):
    t0 = time.time()
    docs = [d for d in store.list_docs(fid) if d.get("indicizzato") and (not doc_ids or d["id"] in doc_ids)]
    eventi, dedup, tot_pag, fatte = [], set(), sum(d.get("pagine", 0) for d in docs), 0
    jobs.progress(job_id, 0.0, "Cerco le date nei documenti…")
    for d in docs:
        for p in store.load_pages(fid, d["id"]):
            if jobs.is_cancelled(job_id):
                return
            fatte += 1
            for iso, fr in eventi_pagina(p.get("text", "")):
                k = (d["id"], iso, re.sub(r"\W+", "", fr.lower())[:70])
                if k in dedup:
                    continue
                dedup.add(k)
                eventi.append({"d": iso, "doc": d["id"], "p": p.get("n"), "l": p.get("label", ""), "t": fr})
            if fatte % 25 == 0:
                jobs.progress(job_id, fatte / max(1, tot_pag), f"{d['nome']} · pagina {fatte} di {tot_pag}")
    store.save_json(fid, "eventi.json", {"costruito": datetime.now().isoformat(timespec="seconds"),
                                         "documenti": [d["id"] for d in docs], "n": len(eventi), "eventi": eventi})
    jobs.log(job_id, f"✓ {len(eventi):,} eventi con data da {tot_pag} pagine in {round(time.time() - t0)} s".replace(",", "."), "success")
    jobs.progress(job_id, 1.0, f"{len(eventi):,} eventi con data".replace(",", "."))
    jobs.emit(job_id, {"type": "done", "n": len(eventi)})


def stato(fid: str) -> dict:
    d = store.load_json(fid, "eventi.json", None)
    if not d:
        return {"presente": False, "n": 0}
    return {"presente": True, "n": d.get("n", 0), "costruito": d.get("costruito", "")}
