"""Documenti commerciali (corrispettivi elettronici) — elenco dal portale.

API: ``/ser/api/documenti/v1/doc/documenti``

- ``dataDal`` / ``dataAl`` in formato ``gg/mm/aaaa``
- l'intervallo non può superare 31 giorni: il periodo viene suddiviso
  in finestre di 30 giorni
- risposta: ``{"totalCount": N, "elencoRisultati": [...]}`` con
  paginazione ``page`` / ``pages`` / ``perPage``
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List

from app.security import get_ca_bundle

BASE = "https://ivaservizi.agenziaentrate.gov.it/ser/api/documenti/v1/doc/documenti/"


def _finestre(dal: str, al: str, giorni: int = 30) -> List[tuple]:
    """Suddivide il periodo in finestre di ``giorni`` (max 31 accettati)."""
    inizio = datetime.strptime(dal, "%d/%m/%Y")
    fine = datetime.strptime(al, "%d/%m/%Y")
    if fine < inizio:
        return []
    out: List[tuple] = []
    corrente = inizio
    while corrente <= fine:
        limite = min(corrente + timedelta(days=giorni - 1), fine)
        out.append((corrente.strftime("%d/%m/%Y"), limite.strftime("%d/%m/%Y")))
        corrente = limite + timedelta(days=1)
    return out


def cerca(
    session,
    headers_cons: Dict[str, str],
    dal: str,
    al: str,
    logger: Callable[..., None],
    per_page: int = 100,
) -> Dict[str, Any]:
    """Elenco dei documenti commerciali nel periodo indicato.

    Returns:
        dict con ``totale`` e ``risultati`` (voci unificate per id).
    """
    from app.engine import unix_ms

    visti: Dict[str, Dict[str, Any]] = {}
    totale = 0
    errori = []

    for d_dal, d_al in _finestre(dal, al):
        pagina = 1
        while True:
            url = (
                f"{BASE}?dataDal={d_dal}&dataAl={d_al}"
                f"&page={pagina}&pages=0&perPage={per_page}&start=1"
                f"&v={unix_ms()}"
            )
            try:
                r = session.get(url, headers=headers_cons, verify=get_ca_bundle(), timeout=30)
            except Exception as e:
                logger(f"Documenti commerciali {d_dal}-{d_al}: errore rete — {e}")
                errori.append(f"{d_dal}-{d_al}: {e}")
                break
            if r.status_code != 200:
                logger(f"Documenti commerciali {d_dal}-{d_al}: HTTP {r.status_code}")
                errori.append(f"{d_dal}-{d_al}: HTTP {r.status_code}")
                break
            try:
                data = r.json()
            except Exception:
                logger("Documenti commerciali: risposta non JSON")
                errori.append("risposta non JSON")
                break

            voci = data.get("elencoRisultati") or []
            totale = max(totale, int(data.get("totalCount") or 0))
            for voce in voci:
                if not isinstance(voce, dict):
                    continue
                chiave = str(voce.get("id") or voce.get("idTrx") or len(visti))
                visti.setdefault(chiave, voce)

            pages = int(data.get("pages") or 0)
            if not voci or pagina >= pages:
                break
            pagina += 1

    logger(f"Documenti commerciali: {len(visti)} elementi (totalCount {totale})")
    return {"totale": totale, "risultati": list(visti.values()), "errori": errori}
