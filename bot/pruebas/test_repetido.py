"""Ticket repetido: se reconoce por cualquier número del ticket y, si ya está facturado, se avisa cuál factura."""
import datetime
import json

from backend import worker


def test_ids_del_ticket():
    d = {"folio": "A12345", "codigo_facturacion": "100847503431112262", "codigos_barras": ["100847503431112262", "ABC"],
         "id_venta": "12"}
    assert worker.ids_del_ticket(d) == ["100847503431112262", "A12345"]


class Conn:
    def __init__(self):
        self.llamadas = []

    def execute(self, sql, params=None):
        self.llamadas.append((" ".join(sql.split()), params))
        return self


def test_ya_facturado_avisa_y_no_borra(monkeypatch):
    terminados = []
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, msj=None, *a, **k: terminados.append((estado, msj)) or estado)
    c = Conn()
    orig = {"id": "orig-1", "fserie": "BE", "ffolio": "455072", "ffecha": datetime.datetime(2026, 12, 12, 10, 57)}
    t = {"id": "nuevo-1", "user_id": "u1", "datos": {}}
    assert worker.marcar_ya_facturado(c, t, {"folio": "201807000010465972", "total": 70}, orig, "w") == "rechazado"
    estado, msj = terminados[0]
    assert "ya está facturado: factura BE455072 del 12/12/2026" in msj
    guardado = json.loads(c.llamadas[0][1][0])
    assert guardado["duplicado_de"] == "orig-1" and "folio" not in guardado
    assert not any(sql.startswith("delete") for sql, _ in c.llamadas)
