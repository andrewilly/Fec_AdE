"""Test per le novità di dicembre: documenti commerciali, DC, filtro, Ric."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pytest


# ── Finestre dei documenti commerciali ───────────────────────────────────

def test_finestre_documenti_commerciali():
    from app.documenti_commerciali import _finestre

    w = _finestre("01/01/2025", "31/03/2025")
    assert len(w) == 3  # 90 giorni => tre finestre da 30
    assert w[0] == ("01/01/2025", "30/01/2025")
    assert w[-1][1] == "31/03/2025"
    for a, b in w:
        giorni = (datetime.strptime(b, "%d/%m/%Y") - datetime.strptime(a, "%d/%m/%Y")).days + 1
        assert giorni <= 30


def test_cerca_documenti_commerciali():
    from app.documenti_commerciali import cerca

    sessione = MagicMock()
    risposta = MagicMock()
    risposta.status_code = 200
    risposta.json.return_value = {
        "totalCount": 2,
        "pages": 1,
        "elencoRisultati": [{"id": "1"}, {"id": "2"}],
    }
    sessione.get.return_value = risposta

    esito = cerca(sessione, {}, "01/01/2025", "20/01/2025", lambda *a, **k: None)
    assert esito["totale"] == 2
    assert len(esito["risultati"]) == 2
    # L'URL chiamato contiene i parametri corretti
    url = sessione.get.call_args[0][0]
    assert "dataDal=01/01/2025" in url and "dataAl=20/01/2025" in url


# ── Corrispettivi DC (documenti commerciali) ─────────────────────────────

def test_dc_elenco_mappa_record():
    from app.corrispettivi_engine import _fetch_dc_elenco

    sessione = MagicMock()
    risposta = MagicMock()
    risposta.status_code = 200
    risposta.json.return_value = {
        "elenco": [
            {"id": "DC1", "dataEmissione": "2025-03-01T10:00:00",
             "imponibileGiornata": "100.00", "impostaGiornata": "22.00"},
        ]
    }
    sessione.get.return_value = risposta

    righe = _fetch_dc_elenco(
        sessione, {}, "01012025", "31032025", "03740460104",
        lambda: "123", lambda *a, **k: None,
    )
    assert len(righe) == 1
    assert righe[0]["idInvio"] == "DC1"
    assert righe[0]["importoParzialeTotale"] == "100.00"
    assert "/corrispettivi/dc/ricerca/dal/01012025/al/31032025" in sessione.get.call_args[0][0]


def test_dc_elenco_vuoto():
    from app.corrispettivi_engine import _fetch_dc_elenco

    sessione = MagicMock()
    risposta = MagicMock()
    risposta.status_code = 200
    risposta.json.return_value = {"messages": [{"message": "Documenti non trovati"}]}
    sessione.get.return_value = risposta

    righe = _fetch_dc_elenco(
        sessione, {}, "01012025", "31032025", "03740460104",
        lambda: "123", lambda *a, **k: None,
    )
    assert righe == []


def test_dc_dettaglio_path():
    from app.corrispettivi_engine import _DETTAGLIO_PATH

    assert _DETTAGLIO_PATH["DC"] == "dc/dettaglio/"


# ── Filtro controparte nelle fatture ─────────────────────────────────────

def test_filtro_controparte_url():
    from app.engine import FEScraperEngine

    url_chiamate = []
    sessione = MagicMock()

    def _get(url, **kw):
        url_chiamate.append(url)
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = {"fatture": []}
        return r

    sessione.get.side_effect = _get
    eng = FEScraperEngine(lambda *a, **k: None)
    eng.session = sessione
    eng.headers_cons = {}

    eng.fetch_invoices("01/01/2025", "31/01/2025", "EMESSE", filtro_controparte="01234567890")
    assert any(
        "/tipoControparte/PARTITA_IVA/idControparte/01234567890" in u for u in url_chiamate
    ), url_chiamate


# ── Nuovi Ric nel Cassetto ───────────────────────────────────────────────

@pytest.mark.parametrize("ric", ["760", "750", "RedQuadro"])
def test_ric_cassetto_presenti(ric):
    from app.cassetto_fiscale_engine import TIPI_DOCUMENTO

    assert ric in TIPI_DOCUMENTO
