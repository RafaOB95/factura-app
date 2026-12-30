"""30/dic/2026 (Santa Fe): un error suelto del portal se reintenta una vez a los 5 minutos y luego con las esperas largas."""
from types import SimpleNamespace

import pytest

from backend import worker

ERROR = "Ha ocurrido un error mientras se procesaba la solicitud"


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, a=None):
        self.sql.append(q)
        return self


@pytest.fixture
def esperas(monkeypatch):
    fin = []
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, msj=None, cap=None, reintentar_en=None:
                        fin.append((estado, reintentar_en)) or estado)
    return fin


def _falla(mensaje, **datos):
    return worker.reintento_por_falla_del_portal(Conn(), {"id": "t", "datos": datos}, "w", SimpleNamespace(mensaje=mensaje), None)


def test_primero_corto_y_despues_largo(esperas):
    assert _falla(ERROR) == "error"
    assert _falla(ERROR, reintento_corto=True) == "error"
    assert _falla(ERROR, reintento_corto=True, reintentos_portal=1) == "error"
    assert esperas == [("error", 300), ("error", 1800), ("error", 7200)]


def test_no_se_insiste_sin_fin(esperas):
    assert _falla(ERROR, reintento_corto=True, reintentos_portal=len(worker.ESPERAS_PORTAL)) is None and not esperas


def test_si_el_portal_pide_esperar_se_respeta(esperas):
    assert _falla("El ticket está en uso, intente en media hora") == "error"
    assert esperas == [("error", 1800)]


def test_los_que_ya_estaban_en_espera_siguen_igual(esperas):
    assert _falla(ERROR, reintentos_portal=1) == "error" and esperas == [("error", 7200)]
