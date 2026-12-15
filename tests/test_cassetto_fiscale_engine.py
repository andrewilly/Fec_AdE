"""
Test per app/cassetto_fiscale_engine.py — Cassetto Fiscale AE.
"""

from unittest.mock import MagicMock, patch, PropertyMock

import pytest

from app.cassetto_fiscale_engine import (
    CassettoFiscaleEngine,
    CassettoFiscaleError,
    CassettoNotInitializedError,
    get_tipi_documento,
    TIPI_DOCUMENTO,
    TIPO_TO_RIC,
    export_json,
    CASSETTO_BASE,
    CASSETTO_HOME,
    CASSETTO_REST,
    CASSETTO_SERVLET,
)


class TestConstants:
    """Test per costanti del modulo."""

    def test_cassetto_base(self):
        assert CASSETTO_BASE == "https://cassetto.agenziaentrate.gov.it"

    def test_cassetto_home(self):
        assert CASSETTO_HOME.startswith(CASSETTO_BASE)

    def test_tipi_documento(self):
        assert "F24" in TIPI_DOCUMENTO
        assert "RED" in TIPI_DOCUMENTO
        assert "730" in TIPI_DOCUMENTO
        assert "770" in TIPI_DOCUMENTO
        assert "IVA" in TIPI_DOCUMENTO
        assert "UNI" in TIPI_DOCUMENTO

    def test_tipo_to_ric(self):
        assert TIPO_TO_RIC["redditi"] == "RED"
        assert TIPO_TO_RIC["730"] == "730"
        assert TIPO_TO_RIC["f24"] == "F24"
        assert TIPO_TO_RIC["iva"] == "IVA"

    def test_get_tipi_documento(self):
        tipi = get_tipi_documento()
        assert "F24" in tipi
        assert tipi["730"] == "Modello 730"


class TestCassettoFiscaleEngineInit:
    """Test per l'inizializzazione della sessione Cassetto."""

    @staticmethod
    def _risposte_init(status_init=200, x_appl="APPL123"):
        home = MagicMock()
        home.status_code = 200
        light = MagicMock()
        light.status_code = 200
        light.headers = {"x-appl": x_appl}
        init = MagicMock()
        init.status_code = status_init
        init.json.return_value = {"chiaveCassetto": "CHIAVE_123", "esito": "OK"}
        entry = MagicMock()
        entry.status_code = 200
        entry.text = "<html></html>"
        return home, light, init, entry

    def test_initial_state(self):
        """Engine appena creato non è inizializzato."""
        engine = CassettoFiscaleEngine(MagicMock(), print)
        assert engine.initialized is False
        assert engine.chiave_cassetto is None

    def test_init_session_success(self):
        """initLight fornisce x-appl, initCassetto è una GET con X-Appl."""
        mock_session = MagicMock()
        home, light, init, entry = self._risposte_init()
        # dopo il cambio cliente si riapre /cassfisc-web: un extra
        mock_session.get.side_effect = [home, light, init, entry, entry, entry]

        engine = CassettoFiscaleEngine(mock_session, print)
        result = engine.init_session()

        assert engine.initialized is True
        assert engine.chiave_cassetto == "CHIAVE_123"
        assert result["chiaveCassetto"] == "CHIAVE_123"

        # home + initLight + initCassetto + cassfisc-web, tutte GET
        assert mock_session.get.call_count == 4
        mock_session.post.assert_not_called()

        url_init = mock_session.get.call_args_list[2][0][0]
        assert "initCassetto" in url_init
        headers_init = mock_session.get.call_args_list[2][1]["headers"]
        assert headers_init.get("X-Appl") == "APPL123"

    def test_init_session_home_fail(self):
        """Home non raggiungibile."""
        mock_session = MagicMock()
        resp = MagicMock()
        resp.status_code = 500
        mock_session.get.return_value = resp

        engine = CassettoFiscaleEngine(mock_session, print)
        with pytest.raises(CassettoFiscaleError, match="Cassetto Fiscale non raggiungibile"):
            engine.init_session()

    def test_init_cassetto_fail(self):
        """initCassetto risponde 403 per due volte → errore."""
        mock_session = MagicMock()
        home, light, init, entry = self._risposte_init(status_init=403)
        mock_session.get.side_effect = [home, light, init, home, init]

        engine = CassettoFiscaleEngine(mock_session, print)
        with pytest.raises(CassettoFiscaleError, match="Init Cassetto Fiscale"):
            engine.init_session()

    def test_init_session_network_error(self):
        """Errore di rete durante init."""
        mock_session = MagicMock()
        from requests import RequestException
        mock_session.get.side_effect = RequestException("Connection refused")

        engine = CassettoFiscaleEngine(mock_session, print)
        with pytest.raises(CassettoFiscaleError, match="Connessione"):
            engine.init_session()


class TestCambiaCliente:
    """Test per il cambio cliente."""

    @staticmethod
    def _engine_inizializzato(mock_session, post_side_effect):
        home = MagicMock(); home.status_code = 200
        light = MagicMock(); light.status_code = 200
        light.headers = {"x-appl": "APPL123"}
        init = MagicMock(); init.status_code = 200
        init.json.return_value = {"esito": "OK"}
        entry = MagicMock(); entry.status_code = 200
        entry.text = "<html></html>"
        # home, initLight, initCassetto, /cassfisc-web e la riapertura
        # dopo il cambio cliente
        mock_session.get.side_effect = [home, light, init, entry, entry, entry]
        mock_session.post.side_effect = post_side_effect
        engine = CassettoFiscaleEngine(mock_session, print)
        engine.init_session()
        return engine

    def test_cambia_cliente_not_initialized(self):
        """cambia_cliente() senza init_session() fallisce."""
        engine = CassettoFiscaleEngine(MagicMock(), print)
        with pytest.raises(CassettoNotInitializedError):
            engine.cambia_cliente("01234567890")

    def test_cambia_cliente_success(self):
        """Cambio cliente riuscito al primo tentativo, con body cf."""
        mock_session = MagicMock()
        ok = MagicMock(); ok.status_code = 200
        ok.json.return_value = {"esito": "OK", "cf": "01234567890"}
        engine = self._engine_inizializzato(mock_session, [ok])

        result = engine.cambia_cliente("01234567890")

        assert engine._current_piva == "01234567890"
        assert result.get("esito") == "OK"
        assert mock_session.post.call_count == 1
        assert mock_session.post.call_args[1]["json"] == {"cf": "01234567890"}

    def test_cambia_cliente_ripiega_su_piva(self):
        """cf risponde 409 → riprova con pIva."""
        mock_session = MagicMock()
        resp_409 = MagicMock(); resp_409.status_code = 409
        resp_409.text = '{"message":"Conflitto"}'
        resp_409.json.return_value = {"message": "Conflitto"}
        ok = MagicMock(); ok.status_code = 200
        ok.json.return_value = {"esito": "OK"}
        engine = self._engine_inizializzato(mock_session, [resp_409, ok])

        result = engine.cambia_cliente("01234567890")

        assert result.get("esito") == "OK"
        assert mock_session.post.call_count == 2
        assert mock_session.post.call_args_list[0][1]["json"] == {"cf": "01234567890"}
        assert mock_session.post.call_args_list[1][1]["json"] == {"pIva": "01234567890"}

    def test_cambia_cliente_entrambi_falliscono(self):
        """cf e pIva danno 409 → errore."""
        mock_session = MagicMock()
        resp_409 = MagicMock(); resp_409.status_code = 409
        resp_409.text = '{"message":"Conflitto"}'
        resp_409.json.return_value = {"message": "Conflitto"}
        engine = self._engine_inizializzato(mock_session, [resp_409, resp_409])

        with pytest.raises(CassettoFiscaleError, match="Cambio cliente non riuscito"):
            engine.cambia_cliente("01234567890")


class TestNavigazione:
    """Test per navigazione servlet."""

    def test_navigate_not_initialized(self):
        """navigate_servlet() senza init_session() fallisce."""
        engine = CassettoFiscaleEngine(MagicMock(), print)
        with pytest.raises(CassettoNotInitializedError):
            engine.navigate_servlet("F24", 2024)

    def test_navigate_with_cambio_cliente(self):
        """Naviga con cambio cliente automatico."""
        mock_session = MagicMock()

        # init_session (home e initLight sono GET, initCassetto è POST)
        mock_session.get.side_effect = [
            MagicMock(status_code=200),  # home
            MagicMock(status_code=200),  # initLight
        ]
        mock_session.post.return_value = MagicMock(
            status_code=200, json=lambda: {"esito": "OK"}  # initCassetto
        )

        # cambia_cliente
        mock_session.post.return_value = MagicMock(
            status_code=200, json=lambda: {"esito": "OK"}
        )

        # servlet
        servlet_resp = MagicMock()
        servlet_resp.status_code = 200
        servlet_resp.text = "<html><table>...</table></html>"

        # Dopo init_session, il side_effect per navigate_servlet
        mock_session.get.side_effect = None
        mock_session.get.return_value = servlet_resp

        engine = CassettoFiscaleEngine(mock_session, print)
        engine._initialized = True  # Simula init già fatto

        status, html = engine.navigate_servlet("F24", 2024, piva="01234567890")
        assert status == 200
        assert "<table>" in html

    def test_parse_table_html(self):
        """Parsing tabella HTML."""
        html_text = """
        <html>
        <body>
        <table class="elenco">
            <tr>
                <th>Data</th>
                <th>Importo</th>
                <th>Stato</th>
            </tr>
            <tr>
                <td>15/03/2024</td>
                <td>1.250,00</td>
                <td>Pagato</td>
            </tr>
            <tr>
                <td>20/06/2024</td>
                <td>850,50</td>
                <td>In elaborazione</td>
            </tr>
        </table>
        </body>
        </html>
        """
        engine = CassettoFiscaleEngine(MagicMock(), print)
        records = engine.parse_table_from_html(html_text)

        assert len(records) == 2
        assert records[0]["Data"] == "15/03/2024"
        assert records[0]["Importo"] == "1.250,00"
        assert records[1]["Stato"] == "In elaborazione"

    def test_parse_table_empty(self):
        """HTML senza tabelle."""
        html_text = "<html><body>Nessun dato disponibile</body></html>"
        engine = CassettoFiscaleEngine(MagicMock(), print)
        records = engine.parse_table_from_html(html_text)
        assert records == []

    def test_parse_table_with_links(self):
        """Tabella con link ai documenti."""
        html_text = """
        <html>
        <body>
        <table>
            <tr><th>Documento</th><th>Data</th></tr>
            <tr>
                <td><a href="/cassfisc-web/download?id=123">F24_2024.pdf</a></td>
                <td>15/03/2024</td>
            </tr>
        </table>
        </body>
        </html>
        """
        engine = CassettoFiscaleEngine(MagicMock(), print)
        records = engine.parse_table_from_html(html_text)

        assert len(records) == 1
        # Il link deve essere convertito in URL assoluto
        assert CASSETTO_BASE in (records[0].get("url") or "")
        assert records[0].get("Documento") == "F24_2024.pdf"

    def test_parse_document_links(self):
        """Estrazione link a documenti."""
        html_text = """
        <html>
        <body>
        <a href="/cassfisc-web/download/f24?anno=2024">F24 2024</a>
        <a href="https://cassetto.agenziaentrate.gov.it/cassfisc-web/doc/730_2023.pdf">730</a>
        </body>
        </html>
        """
        engine = CassettoFiscaleEngine(MagicMock(), print)
        docs = engine.parse_document_links_from_html(html_text)

        assert len(docs) >= 1
        # Almeno un link PDF o download
        found_download = any(
            d["tipo"] in ("DOWNLOAD", "PDF", "PAGINA")
            for d in docs
        )
        assert found_download


class TestImportExport:
    """Test per funzioni di salvataggio."""

    def test_export_json(self, tmpdir):
        """Esportazione JSON."""
        records = [
            {"data": "15/03/2024", "importo": "1250,00"},
            {"data": "20/06/2024", "importo": "850,50"},
        ]
        path = export_json(records, "RSSMRA85M01H501Z", 2024, "F24_GENERICI", str(tmpdir))
        import os
        assert os.path.exists(path)
        import json
        with open(path, "r") as f:
            data = json.load(f)
        assert data["totale"] == 2
        assert data["categoria"] == "F24_GENERICI"
        assert data["cf"] == "RSSMRA85M01H501Z"


@pytest.mark.smoke
def test_cassetto_fiscale_smoke():
    """Smoke test delle funzioni principali."""
    assert CASSETTO_BASE == "https://cassetto.agenziaentrate.gov.it"
    assert len(TIPI_DOCUMENTO) >= 10
    assert TIPO_TO_RIC["redditi"] == "RED"
    assert TIPO_TO_RIC["f24 generici"] == "F24"
    print("Cassetto Fiscale smoke test OK")


class TestLinkDettaglio:
    """parse_dettaglio_links deve accettare i link con indice (F24 pagati)."""

    def test_link_detf24_con_indice(self):
        html_doc = (
            '<html><body>'
            '<a href="/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2026&indice=0&dataDal=&dataAl=">'
            'dettaglio del versamento n.0</a>'
            '</body></html>'
        )
        engine = CassettoFiscaleEngine(MagicMock(), print)
        voci = engine.parse_dettaglio_links(html_doc)
        assert len(voci) == 1
        assert "indice=0" in voci[0]["url"]

    def test_link_cuk_con_protocollo(self):
        html_doc = (
            '<html><body>'
            '<a href="/cassfisc-web/CassettoFiscaleServlet?Ric=CUK&Anno=2025&Protocollo=T123">CU</a>'
            '</body></html>'
        )
        engine = CassettoFiscaleEngine(MagicMock(), print)
        assert len(engine.parse_dettaglio_links(html_doc)) == 1


class TestRiaperturaDopoCambioCliente:
    """Dopo cambia_cliente si riapre /cassfisc-web."""

    def test_chiamata_di_riapertura(self):
        richieste = []

        def _get(url, **kwargs):
            richieste.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.headers = {"x-appl": "A"}
            resp.text = "<html></html>"
            resp.json.return_value = {"esito": "OK"}
            return resp

        mock_session = MagicMock()
        mock_session.get.side_effect = _get
        ok = MagicMock()
        ok.status_code = 200
        ok.json.return_value = {"esito": "OK"}
        mock_session.post.return_value = ok

        engine = CassettoFiscaleEngine(mock_session, print)
        engine.init_session()
        engine.cambia_cliente("03740460104")

        riaperture = [u for u in richieste if u.endswith("/cassfisc-web")]
        # una in init_session, una dopo il cambio cliente
        assert len(riaperture) >= 2, richieste


class TestUnioneLinkDettaglio:
    """Link diretti e link di dettaglio vanno uniti, senza duplicati."""

    def test_link_diretto_piu_dettagli(self, monkeypatch):
        html_lista = (
            '<table><tbody>'
            '<tr><td><a href="/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2015&indice=0&stampa=Q">pdf</a></td></tr>'
            '<tr><td><a href="/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2015&indice=1">d</a></td></tr>'
            '<tr><td><a href="/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2015&indice=2">d</a></td></tr>'
            '</tbody></table>'
        )
        dettaglio = (
            '<span class="hrefStampa">'
            '/cassfisc-web/CassettoFiscaleServlet?Ric=DetF24&Anno=2015&indice=1&stampa=P'
            '</span>'
        )

        engine = CassettoFiscaleEngine(MagicMock(), print)
        engine._initialized = True
        monkeypatch.setattr(engine, "navigate_servlet", lambda *a, **k: (200, html_lista))
        risposta = MagicMock()
        risposta.status_code = 200
        risposta.text = dettaglio
        engine.session.get.return_value = risposta

        records = engine.fetch_document_list("DetF24", 2015)
        assert len(records) == 3, records


class TestVerificaDelega:
    """cambiaCliente risponde 200 anche senza delega: va trattato come errore."""

    def test_verifica_false_solleva(self):
        html_ok = MagicMock(); html_ok.status_code = 200
        html_ok.headers = {"x-appl": "A"}; html_ok.text = "<html></html>"
        html_ok.json.return_value = {"esito": "OK"}
        mock_session = MagicMock()
        mock_session.get.return_value = html_ok

        rifiuto = MagicMock(); rifiuto.status_code = 200
        rifiuto.json.return_value = {
            "cf": "06337620659",
            "verifica": False,
            "messaggio": "La delega non è presente",
        }
        mock_session.post.return_value = rifiuto

        engine = CassettoFiscaleEngine(mock_session, print)
        engine.init_session()
        with pytest.raises(CassettoFiscaleError, match="delega"):
            engine.cambia_cliente("06337620659")
        assert engine._current_piva != "06337620659"


class _FakeSession:
    """Sessione finta che risponde in base al frammento di URL."""

    def __init__(self, regole):
        self.regole = regole

    def _answer(self, url):
        for frammento, stato, payload, headers in self.regole:
            if frammento in url:
                r = MagicMock()
                r.status_code = stato
                r.headers = headers or {}
                r.text = "{}" if payload is not None else ""
                if payload is not None:
                    r.json.return_value = payload
                return r
        r = MagicMock()
        r.status_code = 404
        r.headers = {}
        r.text = ""
        return r

    def get(self, url, **kwargs):
        return self._answer(url)

    def post(self, url, **kwargs):
        return self._answer(url)

    def request(self, method, url, **kwargs):
        return self._answer(url)


class TestCambioUtenzaPortale:
    """Per le deleghe Incaricato si passa dal cambio utenza del portale."""

    @staticmethod
    def _regole():
        return [
            ("CassHomeWeb", 200, None, {}),
            ("initLight", 200, None, {"x-appl": "APPL1"}),
            ("initCassetto", 200, None, {}),
            ("cassfisc-web", 200, None, {}),
            ("cambiaCliente", 200, {"verifica": False, "messaggio": "La delega non è presente"}, {}),
            ("listaIncarichi", 200, {
                "listaIncarichi": [
                    {"codicefiscale": "06337620659", "chiave": "06337620659",
                     "autorizationId": "ABC", "sede": "FOL"},
                ],
            }, {}),
            ("cambiautenza", 409, None, {}),
        ]

    def test_fallback_portale_impersona_il_cliente(self):
        sessione = _FakeSession(self._regole())
        engine = CassettoFiscaleEngine(sessione, print)
        engine.init_session()

        esito = engine.cambia_cliente("06337620659")

        assert esito.get("metodo") == "portale"
        assert engine._current_piva == "06337620659"

    def test_incarico_assente_solleva_errore(self):
        regole = [r for r in self._regole() if r[0] != "listaIncarichi"]
        regole.append(("listaIncarichi", 200, {"listaIncarichi": []}, {}))
        sessione = _FakeSession(regole)
        engine = CassettoFiscaleEngine(sessione, print)
        engine.init_session()

        with pytest.raises(CassettoFiscaleError, match="Cambio cliente non riuscito"):
            engine.cambia_cliente("06337620659")
