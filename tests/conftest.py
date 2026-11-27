"""Configurazione pytest.

Alcuni file in ``tests/`` non sono test unitari: sono sonde manuali che
eseguono login reale e richiedono credenziali, rete e (in alcuni casi)
Playwright con Chromium installato. Vanno lanciati a mano:

    python3 tests/test_ric.py

Per questo vengono esclusi dalla raccolta automatica.
"""

collect_ignore = [
    "debug_cassetto.py",
    "test_cambia_cliente.py",
    "test_cambiautenza.py",
    "test_dich.py",
    "test_dich2.py",
    "test_download_f24.py",
    "test_portale.py",
    "test_redd.py",
    "test_redd_full.py",
    "test_ric.py",
    "test_senza_cambio.py",
]
