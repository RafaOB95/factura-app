"""30/dic/2026 (Corceles): el portal dijo «El ticket se encuentra en una factura global» y el bot lo tomó por falla de la
receta: entró el agente y luego el doctor para llegar a lo mismo."""
import http.server
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from backend import worker
from facturador import motor

RECETA = Path(motor.__file__).parent / "recetas" / "efectifactura.yaml"
PAGINA = """<!doctype html><meta charset="utf-8"><input id="ticketNumber"><input id="stationNumber"><input id="time">
<a href="#" onclick="document.getElementById('r').innerHTML = `%s`; return false">BUSCAR</a><div id="r"></div>
<p>La facturación por este medio solo podrá realizarse dentro del mismo mes del consumo.</p>"""
GLOBAL = "El ticket se encuentra en una factura global"
FORMULARIO = ("<h5>Datos fiscales del receptor</h5><p>Total $100.00</p><label>No gracias, usaré mi RFC</label>"
              "<input id='rfc'><input id='nombre'><input id='email'><input id='domicilioFiscalReceptor'>")
TICKET = {"folio": "00000012345678", "estacion": "01234", "total": 100.0, "fecha": "2026-12-28",
          "texto": "Fecha de compra: 28/12/2026 10:20:30"}
PERFIL = {"rfc": "XAXX010101000", "nombre": "PRUEBA", "correo": "a@b.mx", "cp": "01000", "regimen": "612", "uso_cfdi": "G03"}


@pytest.fixture
def portal():
    servidores = []

    def abrir(respuesta: str) -> str:
        cuerpo = (PAGINA % respuesta).encode()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(cuerpo)

            def log_message(self, *a):
                pass
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        servidores.append(s)
        return f"http://127.0.0.1:{s.server_port}/"
    yield abrir
    for s in servidores:
        s.shutdown()


def _correr(url, tmp_path):
    return motor.facturar(yaml.safe_load(RECETA.read_text(encoding="utf-8")), TICKET, PERFIL, emitir=False,
                          salida=tmp_path, headless=True, variables={"url": url}, permitir_borrador=True)


def test_factura_global_es_respuesta_del_portal(portal, tmp_path):
    res = _correr(portal(GLOBAL), tmp_path)
    assert res.estado == "rechazado" and res.fase == "preparar"
    assert res.datos["rechazo_portal"] is True      # con esto no entra el agente
    assert res.mensaje.strip() == GLOBAL


def test_con_formulario_la_receta_sigue(portal, tmp_path):
    res = _correr(portal(FORMULARIO), tmp_path)
    assert "global" not in (res.mensaje or "") and not res.datos.get("rechazo_portal")
    assert any("verificar_total" in str(b) for b in res.bitacora)   # pasó del buscador y siguió con el formulario


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, a=None):
        self.sql.append((q, a))
        return self


def test_se_cierra_sin_doctor_y_con_que_hacer(monkeypatch):
    fin = []
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, msj=None, captura=None, **k: fin.append((estado, msj)) or estado)
    monkeypatch.setattr(worker, "llamar_doctor", lambda *a: pytest.fail("no hace falta el doctor"))
    c = Conn()
    res = SimpleNamespace(mensaje=GLOBAL, datos={"rechazo_portal": True})
    assert worker.cerrar_en_factura_global(c, {"id": "t", "datos": {}}, "w", res, None) == "rechazado"
    assert json.loads(c.sql[0][1][0])["sin_factura"]["motivo"] == "factura_global"   # el vigilante ya no lo manda al doctor
    assert fin == [("rechazado", worker.MENSAJE_FACTURA_GLOBAL)]
    assert worker.mensaje_cliente(worker.MENSAJE_FACTURA_GLOBAL) == worker.MENSAJE_FACTURA_GLOBAL


@pytest.mark.parametrize("mensaje,del_portal", [
    ("el portal no mostró: ['Datos fiscales del receptor', 'en una factura global']", False),   # mensaje nuestro
    ("El ticket no fue encontrado", True), (None, True)])
def test_lo_demas_sigue_igual(mensaje, del_portal):
    c = Conn()
    res = SimpleNamespace(mensaje=mensaje, datos={"rechazo_portal": del_portal})
    assert worker.cerrar_en_factura_global(c, {"id": "t", "datos": {}}, "w", res, None) is None and not c.sql
