"""Comando: Documenti commerciali — elenco dal portale.

Utilizzo:
    python cli.py documenti --piva 01234567890 --dal 01/01/2025 --al 31/01/2025
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from app.log_config import get_logger

_log = get_logger("cmd.documenti")


def add_args(subparsers):
    p = subparsers.add_parser(
        "documenti",
        help="Elenco documenti commerciali (corrispettivi elettronici)",
    )
    p.add_argument("--piva", required=True, help="Partita IVA o CF del cliente")
    p.add_argument("--dal", required=True, help="Data inizio (gg/mm/aaaa)")
    p.add_argument("--al", required=True, help="Data fine (gg/mm/aaaa)")
    return p


def run(args: Any) -> int:
    from app.config import config
    from app.documenti_commerciali import cerca
    from app.engine import FEScraperEngine

    config.load()
    engine = FEScraperEngine(_log.info)
    engine.login(config.get("CF"), config.get("PIN"), config.get("PASSWORD"))
    piva = engine.select_engine("INTERMEDIARIO", "", args.piva, "FOL")
    engine.get_b2b_tokens()

    esito = cerca(
        engine.session, engine.headers_cons, args.dal, args.al, _log.info,
    )

    anno = args.dal.split("/")[-1]
    cartella = os.path.join("output", piva, anno)
    os.makedirs(cartella, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    percorso = os.path.join(cartella, f"documenti_commerciali_{timestamp}.json")
    with open(percorso, "w", encoding="utf-8") as f:
        json.dump(esito, f, ensure_ascii=False, indent=2)

    print(f"Documenti commerciali: {len(esito['risultati'])} elementi")
    print(f"Salvato in {percorso}")
    return 0 if not esito.get("errori") else 1
