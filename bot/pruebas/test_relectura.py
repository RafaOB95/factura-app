"""Si el portal no encuentra el ticket, se relee la foto (una vez) antes de darlo por rechazado."""
import json
from types import SimpleNamespace

from backend import worker


def test_campos_de_receta():
    receta = {"pasos": [{"llenar": {"#a": "{ticket.codigo_facturacion}", "#b": "{ticket.total|entero_si_cabe}",
                                    "#c": "{ ticket.folio }"}}]}
    assert worker.campos_de_receta(receta) == ["codigo_facturacion", "folio"]


class Conn:
    def __init__(self):
        self.updates = []

    def execute(self, sql, params=None):
        self.updates.append((sql, params))


class Almacen:
    def bajar(self, ruta):
        return b"foto"


def _caso(monkeypatch, mensaje, leidos, datos=None):
    from facturador import lector_ia
    monkeypatch.setattr(worker, "agente_disponible", lambda: True)
    llamadas = []
    monkeypatch.setattr(lector_ia, "releer", lambda foto, campos, motivo: (llamadas.append(campos), leidos)[1])
    t = {"id": "t1", "foto_path": "x.jpg", "datos": datos or {"codigo_facturacion": "00847503431112262"}}
    receta = {"pasos": [{"llenar": {"#s1": "{ticket.codigo_facturacion}"}}]}
    conn = Conn()
    nuevos = worker.releer_si_no_existe(conn, Almacen(), t, receta, SimpleNamespace(mensaje=mensaje), "w")
    return nuevos, llamadas, conn


def test_relee_y_corrige_un_digito(monkeypatch):
    nuevos, llamadas, conn = _caso(monkeypatch, "El número de ticket debe tener 18 dígitos",
                                   {"codigo_facturacion": "100847503431112262"})
    assert nuevos == {"codigo_facturacion": "100847503431112262"}
    assert llamadas == [{"codigo_facturacion": "00847503431112262"}]
    guardado = json.loads(conn.updates[0][1][0])
    assert guardado["codigo_facturacion"] == "100847503431112262" and "relectura_hecha" in guardado


def test_misma_lectura_no_reintenta(monkeypatch):
    nuevos, _, conn = _caso(monkeypatch, "Ticket no encontrado", {"codigo_facturacion": "00847503431112262"})
    assert nuevos == {} and "relectura_hecha" in json.loads(conn.updates[0][1][0])


def test_solo_una_vez(monkeypatch):
    nuevos, llamadas, _ = _caso(monkeypatch, "Ticket no encontrado", {"codigo_facturacion": "9"},
                                datos={"codigo_facturacion": "1", "relectura_hecha": "antes"})
    assert nuevos == {} and llamadas == []


def test_otros_rechazos_no_releen(monkeypatch):
    nuevos, llamadas, _ = _caso(monkeypatch, "El plazo para facturar este ticket ya venció", {"codigo_facturacion": "9"})
    assert nuevos == {} and llamadas == []
