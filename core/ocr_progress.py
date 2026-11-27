"""
Plugin di ocrmypdf: inoltra l'avanzamento reale dell'OCR (pagina per pagina) a una funzione Python.
apply_ocr(..., on_progress=f) chiama f(frazione 0..1, messaggio). Gli OCR sono serializzati
(un solo OCR alla volta), quindi basta una callback globale.
"""
from __future__ import annotations

from ocrmypdf import hookimpl

CALLBACK = None          # funzione(frazione: float, messaggio: str) | None
_FASI = {"scan": (0.0, 0.05), "ocr": (0.05, 0.92), "altro": (0.92, 1.0)}


def _fase(desc: str) -> str:
    d = (desc or "").lower()
    if "ocr" in d or "recogni" in d:
        return "ocr"
    if "scan" in d or "analy" in d:
        return "scan"
    return "altro"


class _Avanzamento:
    def __init__(self, *, total=None, desc=None, unit=None, disable=False, **kwargs):
        self.total = total or 0
        self.desc = desc or ""
        self.unit = unit or ""
        self.n = 0

    def __enter__(self):
        self._notifica()
        return self

    def __exit__(self, *exc):
        self.n = self.total
        self._notifica()
        return False

    def update(self, n=1, *, completed=None):
        self.n = completed if completed is not None else self.n + (n or 0)
        self._notifica()

    def _notifica(self):
        cb = CALLBACK
        if not cb:
            return
        a, b = _FASI[_fase(self.desc)]
        frac = (self.n / self.total) if self.total else 0.0
        frac = max(0.0, min(1.0, frac))
        if _fase(self.desc) == "ocr" and self.total:
            msg = f"OCR italiano · pagina {min(int(self.n), int(self.total))} di {int(self.total)}"
        else:
            msg = {"scan": "OCR · analisi delle pagine", "altro": "OCR · composizione del PDF"}[_fase(self.desc)]
        try:
            cb(a + (b - a) * frac, msg)
        except Exception:
            pass


@hookimpl
def get_progressbar_class():
    return _Avanzamento
