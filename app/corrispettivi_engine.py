import csv
import os
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.security import get_ca_bundle

TIPI_ELENCO = ["RT", "DA", "MC", "CA"]


def date_to_rest(date_str: str) -> str:
    d = datetime.strptime(date_str, "%d/%m/%Y")
    return d.strftime("%d%m%Y")


def parse_amount(val: Any) -> Optional[float]:
    """
    Converte un valore importo in float.
    Supporta stringhe formato italiano (1.234,56) e inglese (1234.56)
    e numeri già float/int (es. da API JSON).

    Restituisce sempre un float pulito (mai stringa) o None se non valido.
    """
    if val is None:
        return None
    # Se è già un numero, restituiscilo direttamente
    if isinstance(val, (int, float)):
        return float(val)
    if not isinstance(val, str):
        return None
    try:
        cleaned = val.replace("+", "").strip()
        if "," in cleaned:
            # Formato italiano: 1.234,56 → rimuovi punti, cambia virgola in punto
            cleaned = cleaned.replace(".", "").replace(",", ".")
        return float(cleaned)
    except (ValueError, AttributeError):
        return None


def _fmt(val) -> str:
    if val is None:
        return ""
    if isinstance(val, float):
        return f"{val:.2f}"
    return str(val)


def _extract_imponibile(record: Dict[str, Any]) -> Optional[float]:
    if record.get("importoParzialeTotale") is not None:
        return parse_amount(record["importoParzialeTotale"])
    return parse_amount(record.get("ammontareTotale"))


def _aliquote_map(riepilogo: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """
    Estrae l'imponibile + imposta per ogni aliquota IVA dal riepilogo.

    Restituisce un dict {aliquota: totale} dove totale = imponibile + imposta
    (importo comprensivo di IVA), incasellato nella colonna corretta
    in base all'aliquota applicata.
    """
    ali: Dict[str, Optional[float]] = {"4": None, "5": None, "10": None, "22": None, "ESENTE": None}
    for r in riepilogo:
        ali_val = r.get("aliquotaIva")
        if ali_val is not None:
            key = str(int(ali_val)) if ali_val == int(ali_val) else str(ali_val)
            if key in ali:
                imponibile = parse_amount(r.get("imponibile")) or 0.0
                imposta = parse_amount(r.get("imposta")) or 0.0
                ali[key] = imponibile + imposta
        natura = r.get("natura", "")
        if natura and ali_val is None:
            imponibile = parse_amount(r.get("imponibile")) or 0.0
            imposta = parse_amount(r.get("imposta")) or 0.0
            ali["ESENTE"] = imponibile + imposta
    return ali


_STANDARD_ALIQUOTE = {4, 5, 10, 22}


def _compute_aliquota(imponibile: float, imposta: float) -> Optional[int]:
    """Calcola l'aliquota IVA dal rapporto imposta/imponibile.

    Tolleranza adattiva: per importi piccoli (< 10€) la tolleranza
    viene aumentata per compensare arrotondamenti al centesimo.
    Per importi >= 10€, tolleranza stretta (0.1%).
    """
    if not imponibile or imponibile == 0:
        return None
    ratio = imposta / imponibile * 100
    # Tolleranza adattiva per compensare arrotondamenti al centesimo
    if imponibile < 1.0:
        toll = 10.0    # Molto permissivo sotto 1€
    elif imponibile < 10.0:
        toll = 2.0     # Permissivo tra 1€ e 10€
    else:
        toll = 0.1     # Stretto sopra 10€
    for std in sorted(_STANDARD_ALIQUOTE, reverse=True):
        if abs(ratio - std) < toll:
            return std
    return None


def _scomponi_atipico(
    imponibile: float,
    imposta: float,
) -> Dict[str, Optional[float]]:
    """Tenta di scomporre un record con aliquota mista.

    Euristico: prova ogni aliquota standard (22 → 10 → 5 → 4).
    Per ogni aliquota calcola:
      imponibile_aliquota = imposta / aliquota
      esente = imponibile_totale - imponibile_aliquota
    Se esente >= 0 ed è "tondo" (multiplo di 0.05 o differenza < 1%)
    la scomposizione è considerata valida.

    Returns:
        dict con chiavi "4", "5", "10", "22", "ESENTE"
        contenente il totale (imponibile+imposta) per ogni aliquota,
        oppure None per le aliquote non presenti.
    """
    ali: Dict[str, Optional[float]] = {
        "4": None, "5": None, "10": None, "22": None, "ESENTE": None,
    }

    for ali_val in (22, 10, 5, 4):
        if imposta == 0:
            # Imposta zero → tutto esente
            ali["ESENTE"] = imponibile
            break
        imponibile_aliquota = imposta / (ali_val / 100.0)
        if imponibile_aliquota > imponibile:
            continue  # Aliquota troppo bassa (imponibile > totale)

        esente = imponibile - imponibile_aliquota
        # Verifica se esente è "tondo" o se è una parte ragionevole
        esente_arrotondato = round(esente, 2)
        diff = abs(esente - esente_arrotondato)

        # Criterio: esente tondo (diff < 0.01) OPPURE
        # esente è una parte ragionevole del totale (> 1%)
        if diff < 0.01 or esente / max(imponibile, 0.01) > 0.01:
            totale_aliquota = imponibile_aliquota + imposta
            totale_aliquota = round(totale_aliquota, 2)
            esente_round = round(esente, 2)

            # Solo se esente è >= 0
            if esente_round >= 0:
                ali[str(ali_val)] = totale_aliquota
                if esente_round > 0:
                    ali["ESENTE"] = esente_round
                return ali

    # Fallback: se nessuna scomposizione funziona,
    # metti TUTTO nell'aliquota più vicina
    ratio = imposta / max(imponibile, 0.01) * 100 if imposta else 0
    for std in sorted(_STANDARD_ALIQUOTE, reverse=True):
        if abs(ratio - std) < 5.0:
            ali[str(std)] = round(imponibile + imposta, 2)
            return ali

    # Ultimo fallback: tutto a 22%
    ali["22"] = round(imponibile + imposta, 2)
    return ali


def _extract_dettaglio_iva(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Estrae il dettaglio IVA da un record corrispettivi.

    Strategie:
      1. Array 'riepilogo'/'dettaglioIva'/'aliquote'.
      2. Campo 'aliquotaIva'/'aliquota' a livello top.
      3. Calcolo inverso: rate = round(imposta / imponibile).
    """
    for key in ("riepilogo", "dettaglioIva", "aliquote", "linee"):
        val = record.get(key)
        if isinstance(val, list) and val:
            return val
    for ali_key in ("aliquotaIva", "aliquota"):
        ali_val = record.get(ali_key)
        if ali_val is not None:
            imponibile = (record.get("imponibile") or record.get("importoParzialeTotale") or record.get("ammontareTotale"))
            imposta = record.get("imposta") or record.get("impostaTotale")
            return [{"aliquotaIva": ali_val, "imponibile": imponibile, "imposta": imposta}]
    # 3. Calcolo rate da imposta/imponibile (API senza aliquota esplicita)
    imponibile = record.get("importoParzialeTotale") or record.get("ammontareTotale")
    imposta = record.get("impostaTotale")
    if imponibile and imposta:
        imponibile_f = parse_amount(imponibile)
        imposta_f = parse_amount(imposta)
        if imponibile_f and imponibile_f > 0:
            ali = _compute_aliquota(imponibile_f, imposta_f)
            if ali is not None:
                return [{"aliquotaIva": ali, "imponibile": str(imponibile_f), "imposta": str(imposta_f)}]
    return []


def _extract_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    riepilogo = _extract_dettaglio_iva(record)
    ali = _aliquote_map(riepilogo)

    # Se nessuna aliquota è stata trovata (ali tutte None),
    # prova la scomposizione euristica per record atipici
    if all(v is None for v in ali.values()):
        imponibile = _extract_imponibile(record)
        imposta = parse_amount(record.get("impostaTotale"))
        if imponibile and imposta and imponibile > 0:
            scomposti = _scomponi_atipico(imponibile, imposta)
            for k, v in scomposti.items():
                if v is not None:
                    if k == "ESENTE":
                        ali["ESENTE"] = v
                    else:
                        ali[k] = v

    return {
        "id_invio": record.get("idInvio", ""),
        "matricola": record.get("matricolaDispositivo", ""),
        "tipo_dispositivo": record.get("tipoDispositivo", ""),
        "data_rilevazione": record.get("timeRilevazione", ""),
        "annullati": parse_amount(record.get("annullati")) or parse_amount(record.get("annullato")) or 0,
        "resi": parse_amount(record.get("resi")) or 0,
        "imponibile": _extract_imponibile(record),
        "imposta": parse_amount(record.get("impostaTotale")),
        "ali_4": ali["4"],
        "ali_5": ali["5"],
        "ali_10": ali["10"],
        "ali_22": ali["22"],
        "esente": ali["ESENTE"],
        "tipo_corrispettivo": "",
    }


_DETTAGLIO_PATH = {
    "RT": "dettaglio/RT",
    "DA": "dettaglio/DA",
    "CA": "dettagliocarburanti/CA",
    "RC": "rc/dettaglio/",
    "DC": "dc/dettaglio/",
}


def _righe_dettaglio(data: Any) -> List[Dict[str, Any]]:
    """Normalizza le righe di dettaglio dei vari tipi nel formato interno.

    Formato interno: {"aliquotaIva", "imponibile", "imposta", "natura"}.
    """
    if not isinstance(data, dict):
        return []
    candidati: List[Any] = []
    for chiave in ("datiContabiliRT_MC", "datiContabili_AC", "lista"):
        valore = data.get(chiave)
        if isinstance(valore, list):
            candidati = valore
            break
    if not candidati:
        blocco_da = data.get("datiContabiliDA")
        if isinstance(blocco_da, dict) and isinstance(blocco_da.get("lista"), list):
            candidati = blocco_da["lista"]

    out: List[Dict[str, Any]] = []
    for riga in candidati:
        if not isinstance(riga, dict):
            continue
        aliquota = riga.get("aliquota")
        if aliquota is None:
            aliquota = riga.get("aliquotaIva")
        out.append({
            "aliquotaIva": aliquota,
            "imponibile": riga.get("imponibile"),
            "imposta": riga.get("imposta"),
            "natura": riga.get("natura") or "",
        })
    return out


def _fetch_dettaglio_aliquote(
    session,
    headers_cons: Dict[str, str],
    tipo: str,
    id_invio: str,
    unix_ms_func: Callable[[], str],
    logger,
) -> Optional[List[Dict[str, Any]]]:
    """Scarica il dettaglio per aliquota di un singolo corrispettivo.

    L'identificativo va concatenato al tipo, senza separatore:
        /corrispettivi/dettaglio/RT{id}
        /corrispettivi/dettaglio/DA{id}
        /corrispettivi/dettagliocarburanti/CA{id}
        /corrispettivi/rc/dettaglio/{id}     (con separatore)

    Restituisce la lista di righe normalizzate, oppure None.
    """
    percorso = _DETTAGLIO_PATH.get(tipo)
    if not percorso:
        return None
    base = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-services/rs"
    url = f"{base}/corrispettivi/{percorso}{id_invio}?v={unix_ms_func()}"
    try:
        r = session.get(url, headers=headers_cons, timeout=20, verify=get_ca_bundle())
    except Exception as e:
        logger(f"   dettaglio {tipo} {id_invio}: errore rete — {e}")
        return None
    if r.status_code != 200:
        logger(f"   dettaglio {tipo} {id_invio}: HTTP {r.status_code}")
        return None
    try:
        data = r.json()
    except Exception:
        logger(f"   dettaglio {tipo} {id_invio}: risposta non JSON")
        return None
    righe = _righe_dettaglio(data)
    if not righe:
        messaggio = ""
        if isinstance(data, dict):
            messaggi = data.get("messages") or []
            if messaggi and isinstance(messaggi[0], dict):
                messaggio = str(messaggi[0].get("message", ""))[:60]
        logger(f"   dettaglio {tipo} {id_invio}: nessuna riga {messaggio}".rstrip())
        return None
    return righe


def _map_dettaglio_righe(righe: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """Mappa le righe reali di dettaglio nelle colonne 4/5/10/22/Esente."""
    out: Dict[str, Optional[float]] = {"4": None, "5": None, "10": None, "22": None, "ESENTE": None}
    for riga in righe:
        aliquota = parse_amount(riga.get("aliquotaIva"))
        imponibile = parse_amount(riga.get("imponibile")) or 0.0
        imposta = parse_amount(riga.get("imposta")) or 0.0
        natura = str(riga.get("natura") or "").strip()
        if aliquota is None:
            aliquota = 0.0
        if aliquota < 0.005:
            # aliquota zero = operazione esente / non imponibile
            out["ESENTE"] = round((out["ESENTE"] or 0.0) + imponibile, 2)
            continue
        chiave = str(int(round(aliquota)))
        if chiave not in out:
            # aliquota fuori standard: attribuisce alla più vicina
            chiave = str(min(_STANDARD_ALIQUOTE, key=lambda s: abs(s - aliquota)))
        out[chiave] = round((out[chiave] or 0.0) + imponibile + imposta, 2)
    return out


def _fetch_rc_elenco(
    session,
    headers_cons: Dict[str, str],
    dal_r: str,
    al_r: str,
    piva: str,
    unix_ms_func: Callable[[], str],
    logger,
) -> List[Dict[str, Any]]:
    """Elenco delle ricevute commerciali (tipo RC).

    Endpoint dedicato: /corrispettivi/rc/ricerca/dal/{d}/al/{a}/piva/{p}
    """
    base = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-services/rs"
    url = (
        f"{base}/corrispettivi/rc/ricerca/dal/{dal_r}/al/{al_r}/piva/{piva}"
        f"?v={unix_ms_func()}"
    )
    try:
        r = session.get(url, headers=headers_cons, timeout=20, verify=get_ca_bundle())
    except Exception as e:
        logger(f"Corrispettivi [RC]: errore rete — {e}")
        return []
    if r.status_code != 200:
        logger(f"Corrispettivi [RC]: HTTP {r.status_code}")
        return []
    try:
        data = r.json()
    except Exception:
        logger("Corrispettivi [RC]: risposta non JSON")
        return []
    righe = data.get("elenco") if isinstance(data, dict) else None
    if not isinstance(righe, list):
        return []

    out: List[Dict[str, Any]] = []
    for riga in righe:
        if not isinstance(riga, dict):
            continue
        id_invio = riga.get("idUnivoco") or riga.get("idInvio")
        if not id_invio:
            continue
        out.append({
            "idInvio": id_invio,
            "matricolaDispositivo": riga.get("matricolaDispositivo", ""),
            "timeRilevazione": riga.get("timeRilevazione", ""),
            "importoParzialeTotale": riga.get("importoTotaleImponibile"),
            "impostaTotale": riga.get("importoTotaleImposta"),
        })
    logger(f"Corrispettivi [RC]: {len(out)} record trovati")
    return out


def _fetch_dc_elenco(
    session,
    headers_cons: Dict[str, str],
    dal_r: str,
    al_r: str,
    piva: str,
    unix_ms_func: Callable[[], str],
    logger,
) -> List[Dict[str, Any]]:
    """Elenco dei documenti commerciali (tipo DC).

    Endpoint dedicato: /corrispettivi/dc/ricerca/dal/{d}/al/{a}/piva/{p}
    """
    base = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-services/rs"
    url = (
        f"{base}/corrispettivi/dc/ricerca/dal/{dal_r}/al/{al_r}/piva/{piva}"
        f"?v={unix_ms_func()}"
    )
    try:
        r = session.get(url, headers=headers_cons, timeout=20, verify=get_ca_bundle())
    except Exception as e:
        logger(f"Corrispettivi [DC]: errore rete — {e}")
        return []
    if r.status_code != 200:
        logger(f"Corrispettivi [DC]: HTTP {r.status_code}")
        return []
    try:
        data = r.json()
    except Exception:
        logger("Corrispettivi [DC]: risposta non JSON")
        return []
    if not isinstance(data, dict):
        return []
    righe = None
    for chiave in ("elenco", "corrispettivi", "elencoRisultati", "documenti"):
        valore = data.get(chiave)
        if isinstance(valore, list):
            righe = valore
            break
    if not righe:
        messaggio = ""
        messaggi = data.get("messages") or []
        if messaggi and isinstance(messaggi[0], dict):
            messaggio = str(messaggi[0].get("message", ""))[:60]
        logger(f"Corrispettivi [DC]: 0 record {messaggio}".rstrip())
        return []

    out: List[Dict[str, Any]] = []
    for riga in righe:
        if not isinstance(riga, dict):
            continue
        id_invio = riga.get("id") or riga.get("idInvio") or riga.get("idUnivoco")
        if not id_invio:
            continue
        out.append({
            "idInvio": id_invio,
            "matricolaDispositivo": riga.get("matricolaDispositivo", ""),
            "timeRilevazione": riga.get("dataEmissione") or riga.get("timeRilevazione", ""),
            "importoParzialeTotale": riga.get("imponibileGiornata"),
            "impostaTotale": riga.get("impostaGiornata") or riga.get("imposta"),
            "tipoDispositivo": "DC",
        })
    logger(f"Corrispettivi [DC]: {len(out)} record trovati")
    return out


def fetch_elenco(
    session,
    headers_cons: Dict[str, str],
    dal: str,
    al: str,
    piva: str,
    unix_ms_func: Callable[[], str],
    logger,
    cf: str = "",
    pin: str = "",
    password: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]], List[Dict[str, Any]]]:
    """Scarica i corrispettivi del periodo e ne ricostruisce le aliquote.

    Per ogni tipologia (RT, DA, MC, CA e RC) legge l'elenco dal portale e,
    per i record la cui aliquota non è deducibile con certezza dai totali,
    richiede il dettaglio puntuale che riporta la ripartizione reale per
    aliquota IVA.

    Returns:
        (records, id_atipici, raw_records) dove `id_atipici` contiene i
        record rimasti senza dettaglio, da trattare con l'euristica.
    """
    base = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-services/rs"
    dal_r = date_to_rest(dal)
    al_r = date_to_rest(al)

    sintesi_url = (
        f"{base}/corrispettivi/sintesi/dal/{dal_r}/al/{al_r}/piva/{piva}?v={unix_ms_func()}"
    )
    r = session.get(sintesi_url, headers=headers_cons, verify=get_ca_bundle())
    if r.status_code != 200:
        logger(f"Corrispettivi: sintesi non disponibile (HTTP {r.status_code})")
        return [], {}, []

    sintesi = r.json()
    totale_invii = int(sintesi.get("registratoriInvii", 0) or 0)
    logger(f"Corrispettivi: sintesi OK — registratoriInvii={totale_invii}")

    all_records: List[Dict[str, Any]] = []
    all_raw: List[Dict[str, Any]] = []
    id_atipici: Dict[int, Dict[str, Any]] = {}

    for tipo in list(TIPI_ELENCO) + ["RC", "DC"]:
        if tipo == "RC":
            rows = _fetch_rc_elenco(session, headers_cons, dal_r, al_r, piva, unix_ms_func, logger)
        elif tipo == "DC":
            rows = _fetch_dc_elenco(session, headers_cons, dal_r, al_r, piva, unix_ms_func, logger)
        else:
            url = (
                f"{base}/corrispettivi/sintesi/elenco"
                f"/dal/{dal_r}/al/{al_r}/piva/{piva}/tipoCorrispettivo/{tipo}"
                f"?v={unix_ms_func()}"
            )
            r = session.get(url, headers=headers_cons, verify=get_ca_bundle())
            if r.status_code != 200:
                logger(f"Corrispettivi [{tipo}]: HTTP {r.status_code} — saltato")
                continue
            data = r.json()
            rows = data.get("corrispettivi", [])
            messaggi = data.get("messages", []) or []
            if any(m.get("severity") == "ERROR" for m in messaggi):
                dettaglio_err = "; ".join(
                    m.get("message", "") for m in messaggi if m.get("severity") == "ERROR"
                )
                logger(f"Corrispettivi [{tipo}]: errore API — {dettaglio_err}")
                continue

        if not rows:
            if tipo not in ("RC", "DC"):
                logger(f"Corrispettivi [{tipo}]: 0 record — documenti non trovati")
            continue

        logger(f"Corrispettivi [{tipo}]: {len(rows)} record trovati")

        estratti: List[Dict[str, Any]] = []
        for rec in rows:
            ext = _extract_fields(rec)
            ext["tipo_corrispettivo"] = tipo
            ext["dettaglio_reale"] = False
            estratti.append(ext)

        # Dettaglio puntuale: solo per i record il cui tasso non è univoco
        arricchiti = 0
        for i, ext in enumerate(estratti):
            id_invio = rows[i].get("idInvio")
            if not id_invio:
                continue
            aliquota_certa = _compute_aliquota(
                ext.get("imponibile") or 0.0, ext.get("imposta") or 0.0
            )
            if aliquota_certa is not None:
                continue
            righe = _fetch_dettaglio_aliquote(
                session, headers_cons, tipo, str(id_invio), unix_ms_func, logger
            )
            if not righe:
                continue
            mappa = _map_dettaglio_righe(righe)
            ext["ali_4"] = mappa["4"]
            ext["ali_5"] = mappa["5"]
            ext["ali_10"] = mappa["10"]
            ext["ali_22"] = mappa["22"]
            ext["esente"] = mappa["ESENTE"]
            ext["dettaglio_reale"] = True
            arricchiti += 1

        if arricchiti:
            logger(f"Corrispettivi [{tipo}]: dettaglio reale su {arricchiti} record")

        # Record rimasti senza dettaglio e con tasso non univoco
        for i, ext in enumerate(estratti):
            if ext.get("dettaglio_reale"):
                continue
            if _compute_aliquota(ext.get("imponibile") or 0.0, ext.get("imposta") or 0.0) is not None:
                continue
            id_invio = rows[i].get("idInvio")
            try:
                chiave = int(str(id_invio))
            except (TypeError, ValueError):
                chiave = None
            if chiave:
                id_atipici[chiave] = ext

        all_records.extend(estratti)
        all_raw.extend(rows)

    logger(
        f"Corrispettivi: {len(all_records)} record totali, "
        f"{len(id_atipici)} senza dettaglio (euristica)"
    )
    return all_records, id_atipici, all_raw


def export_csv(
    records: List[Dict[str, Any]],
    piva: str,
    dal: str,
    al: str,
    output_root: str,
    run_ts: str,
    anno: Optional[int] = None,
) -> str:
    # Nuova struttura Fase 2: output/{PIVA}/{ANNO}/corrispettivi/
    if anno is None:
        try:
            anno = int(dal.split("/")[2])
        except (ValueError, IndexError):
            anno = datetime.now().year
    folder = os.path.join(output_root, piva, str(anno), "corrispettivi")
    os.makedirs(folder, exist_ok=True)

    dal_fmt = dal.replace("/", "")
    al_fmt = al.replace("/", "")
    filename = f"corrispettivi_{dal_fmt}_{al_fmt}_{run_ts}.csv"
    path = os.path.join(folder, filename)

    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([
            "ID Invio", "Matricola dispositivo", "Tipo dispositivo",
            "Partita IVA", "Data rilevazione", "Annullati", "Resi",
            "Imponibile Giornata", "Imposta giornata",
            "Aliquota 4%", "Aliquota 5%", "Aliquota 10%", "Aliquota 22%", "Esente",
        ])
        for rec in records:
            writer.writerow([
                rec.get("id_invio", ""),
                rec.get("matricola", ""),
                rec.get("tipo_dispositivo", ""),
                piva,
                rec.get("data_rilevazione", ""),
                _fmt(rec.get("annullati")),
                _fmt(rec.get("resi")),
                _fmt(rec.get("imponibile")),
                _fmt(rec.get("imposta")),
                _fmt(rec.get("ali_4")),
                _fmt(rec.get("ali_5")),
                _fmt(rec.get("ali_10")),
                _fmt(rec.get("ali_22")),
                _fmt(rec.get("esente")),
            ])

    return path


def save_to_db(
    records: List[Dict[str, Any]],
    piva: str,
    logger,
) -> int:
    from app.database import get_session_factory, Corrispettivi, init_db

    init_db()
    Session = get_session_factory()
    db = Session()
    inserted = 0
    try:
        for rec in records:
            row = Corrispettivi(
                piva=piva,
                tipo_corrispettivo=rec.get("tipo_corrispettivo", ""),
                data_ora_rilevazione=rec.get("data_rilevazione"),
                imponibile_vendite=rec.get("imponibile"),
                imposta_vendite=rec.get("imposta"),
                id_invio=rec.get("id_invio", ""),
                matricola=rec.get("matricola", ""),
                importato_il=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            exists = (
                db.query(Corrispettivi)
                .filter_by(piva=piva, id_invio=rec.get("id_invio", ""))
                .first()
            )
            if not exists:
                db.add(row)
                inserted += 1
        db.commit()
    except Exception as e:
        db.rollback()
        logger(f"Corrispettivi DB: errore durante il salvataggio — {e}")
        raise
    finally:
        db.close()

    return inserted


def _safe_float(val: Any) -> Optional[float]:
    """Converte in float, restituisce None se non valido.

    Supporta sia già-float che stringhe formato IT (1.234,56) e EN (1234.56).
    Non restituisce mai stringhe o altri tipi — sempre float o None.
    """
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        return parse_amount(val)
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


# ─── Intestazioni fisse formato corrispettivi ──────────────────────────
# Colonne: ID Invio;Matricola dispositivo;Tipo dispositivo;Partita IVA;
#   Data rilevazione;Annullati;Resi;Imponibile Giornata;Imposta giornata;
#   Aliquota 4%;Aliquota 5%;Aliquota 10%;Aliquota 22%;Esente;
_RECU_HEADERS = [
    "ID Invio",
    "Matricola dispositivo",
    "Tipo dispositivo",
    "Partita IVA",
    "Data rilevazione",
    "Annullati",
    "Resi",
    "Imponibile Giornata",
    "Imposta giornata",
    "Aliquota 4%",
    "Aliquota 5%",
    "Aliquota 10%",
    "Aliquota 22%",
    "Esente",
]


def export_xlsx(
    records: List[Dict[str, Any]],
    piva: str,
    dal: str,
    al: str,
    output_root: str,
    run_ts: str,
    anno: Optional[int] = None,
) -> str:
    """
    Esporta i corrispettivi in formato Excel (.xlsx).

    Colonne fisse: ID Invio, Matricola dispositivo, Tipo dispositivo,
    Partita IVA, Data rilevazione, Annullati, Resi,
    Imponibile Giornata, Imposta giornata,
    Aliquota 4%, Aliquota 5%, Aliquota 10%, Aliquota 22%, Esente.

    I valori nelle colonne aliquote sono presi dal 'riepilogo' di ogni
    record e incasellati nella colonna corrispondente all'aliquota IVA
    applicata. Numeri in formato #,##0.00.
    """
    # Assicura che _libs sia nel path per openpyxl
    import sys
    _libs_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "_libs")
    if os.path.isdir(_libs_path) and _libs_path not in sys.path:
        sys.path.insert(0, _libs_path)

    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    if anno is None:
        try:
            anno = int(dal.split("/")[2])
        except (ValueError, IndexError):
            anno = datetime.now().year

    folder = os.path.join(output_root, piva, str(anno), "corrispettivi")
    os.makedirs(folder, exist_ok=True)

    dal_fmt = dal.replace("/", "")
    al_fmt = al.replace("/", "")
    filename = f"corrispettivi_{dal_fmt}_{al_fmt}_{run_ts}.xlsx"
    path = os.path.join(folder, filename)

    headers = _RECU_HEADERS
    wb = Workbook()
    ws = wb.active
    ws.title = "Corrispettivi"

    # Intestazioni in grassetto
    bold_font = Font(bold=True)
    for col, h in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=h).font = bold_font

    # Colonne con formato #,##0.00: Annullati=6, Resi=7, Imponibile=8,
    # Imposta=9, Aliquota 4%=10, 5%=11, 10%=12, 22%=13, Esente=14
    _DECIMAL_COLS = {6, 7, 8, 9, 10, 11, 12, 13, 14}

    for row_idx, rec in enumerate(records, 2):
        # ID Invio come numero
        try:
            id_invio = int(rec.get("id_invio", 0))
        except (ValueError, TypeError):
            id_invio = rec.get("id_invio", "")

        # Partita IVA come numero
        try:
            piva_num = int(piva)
        except (ValueError, TypeError):
            piva_num = piva

        # Data rilevazione come datetime
        data_raw = rec.get("data_rilevazione", "")
        if data_raw and isinstance(data_raw, str):
            try:
                data_rilevazione = datetime.fromisoformat(data_raw.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                data_rilevazione = data_raw
        else:
            data_rilevazione = data_raw

        # I valori aliquote sono già estratti da _extract_fields come
        # ali_4, ali_5, ali_10, ali_22, esente (imponibile + imposta)
        values: List[Any] = [
            id_invio,
            rec.get("matricola", ""),
            rec.get("tipo_dispositivo", ""),
            piva_num,
            data_rilevazione,
            _safe_float(rec.get("annullati")),
            _safe_float(rec.get("resi")),
            _safe_float(rec.get("imponibile")),
            _safe_float(rec.get("imposta")),
            _safe_float(rec.get("ali_4")),
            _safe_float(rec.get("ali_5")),
            _safe_float(rec.get("ali_10")),
            _safe_float(rec.get("ali_22")),
            _safe_float(rec.get("esente")),
        ]

        for col, val in enumerate(values, 1):
            cell = ws.cell(row=row_idx, column=col, value=val)
            if col in _DECIMAL_COLS:
                cell.number_format = '#,##0.00'
            elif col in (1, 4) and isinstance(val, int):
                # ID Invio e Partita IVA come numeri interi (no decimali)
                cell.number_format = '0'

    # Larghezza colonne
    for col_idx, h in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = max(len(h) + 2, 14)

    wb.save(path)
    return path


def _finestre_90(dal: str, al: str) -> List[Tuple[str, str]]:
    """Suddivide il periodo in finestre di 90 giorni.

    Il portale rifiuta intervalli più lunghi con "Range di date errato.".
    """
    inizio = datetime.strptime(dal, "%d/%m/%Y")
    fine = datetime.strptime(al, "%d/%m/%Y")
    if fine < inizio:
        return []
    out: List[Tuple[str, str]] = []
    corrente = inizio
    while corrente <= fine:
        limite = corrente + timedelta(days=89)
        if limite > fine:
            limite = fine
        out.append((corrente.strftime("%d/%m/%Y"), limite.strftime("%d/%m/%Y")))
        corrente = limite + timedelta(days=1)
    return out


def _prepara_cons(session, headers_cons: Dict[str, str], logger) -> None:
    """Apre la home del servizio di consultazione (best effort)."""
    url = "https://ivaservizi.agenziaentrate.gov.it/portale/web/guest"
    try:
        r = session.get(url, headers=headers_cons, timeout=15, verify=get_ca_bundle())
        logger(f"Corrispettivi: prepara consultazione HTTP {r.status_code}")
    except Exception as e:
        logger(f"Corrispettivi: prepara consultazione non riuscita — {e}")


def run(
    session,
    headers_cons: Dict[str, str],
    dal: str,
    al: str,
    piva: str,
    cfg: Dict[str, str],
    unix_ms_func: Callable[[], str],
    logger,
    output_root: str = "output",
    run_ts: Optional[str] = None,
    anno: Optional[int] = None,
    cf: str = "",
    pin: str = "",
    password: str = "",
) -> bool:
    if run_ts is None:
        run_ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    logger(f"\nCorretta avvio download corrispettivi [{dal} → {al}]...")

    _prepara_cons(session, headers_cons, logger)
    chunks = _finestre_90(dal, al)
    logger(f"Corrispettivi: {len(chunks)} finestre da 90 giorni")
    all_records: List[Dict[str, Any]] = []
    all_atipici: Dict[int, Dict[str, Any]] = {}

    for d_dal, d_al in chunks:
        try:
            records, atipici, _ = fetch_elenco(
                session, headers_cons, d_dal, d_al, piva, unix_ms_func, logger,
                cf=cf, pin=pin, password=password,
            )
            all_records.extend(records)
            all_atipici.update(atipici)
        except Exception as e:
            logger(f"Corrispettivi chunk [{d_dal} → {d_al}]: errore — {e}")

    if all_atipici:
        logger(
            f"Corrispettivi: {len(all_atipici)} record senza dettaglio, "
            f"aliquote ricostruite con euristica"
        )

    if not all_records:
        logger("Corrispettivi: nessun record da salvare.")
        return True

    try:
        xlsx_path = export_xlsx(all_records, piva, dal, al, output_root, run_ts, anno=anno)
        logger(f"Corrispettivi: Excel salvato in {xlsx_path} ({len(all_records)} righe)")
    except Exception as e:
        logger(f"Corrispettivi: errore export Excel — {e}")
        # Fallback a CSV se Excel fallisce
        try:
            csv_path = export_csv(all_records, piva, dal, al, output_root, run_ts, anno=anno)
            logger(f"Corrispettivi: fallback CSV salvato in {csv_path}")
        except Exception as e2:
            logger(f"Corrispettivi: anche fallback CSV fallito — {e2}")
            return False

    if cfg.get("WRITE", "1") == "0":
        try:
            if xlsx_path:
                os.remove(xlsx_path)
            logger("Corrispettivi WRITE=0: rimosso file Excel")
        except Exception:
            pass

    if cfg.get("DB", "0") == "1":
        try:
            n = save_to_db(all_records, piva, logger)
            logger(f"Corrispettivi DB: {n} nuovi record inseriti su {len(all_records)} totali")
        except Exception as e:
            logger(f"Corrispettivi DB: errore — {e}")

    return True
