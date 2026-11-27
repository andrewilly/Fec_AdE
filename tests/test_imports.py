"""Verifica che ogni modulo del progetto sia importabile.

Serve a intercettare errori che nessun test funzionale tocca: nomi rimossi
dal namespace, import pigri mal posizionati, annotazioni valutate all'import.
Sono errori che si manifestano solo a runtime, spesso solo nell'eseguibile
compilato (vedi il caso ``OutputManager`` in ``app/runner.py``).
"""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _moduli(package: str):
    """Elenca i moduli importabili di un package."""
    pkg = importlib.import_module(package)
    nomi = [f"{package}.{m.name}" for m in pkgutil.iter_modules(pkg.__path__)]
    return sorted(nomi)


def _tutti_i_moduli():
    nomi = ["cli", "menu"]
    for package in ("app", "commands"):
        nomi.extend(_moduli(package))
    return nomi


DEPENDENZE_OPZIONALI = ("playwright",)


@pytest.mark.parametrize("nome", _tutti_i_moduli())
def test_modulo_importabile(nome):
    try:
        importlib.import_module(nome)
    except ModuleNotFoundError as exc:
        mancante = (exc.name or "").split(".")[0]
        if mancante in DEPENDENZE_OPZIONALI:
            pytest.skip(f"dipendenza opzionale assente: {mancante}")
        raise AssertionError(f"{nome} non importabile: manca {exc.name}") from exc
