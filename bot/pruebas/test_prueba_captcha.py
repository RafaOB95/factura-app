"""31/dic/2026: prueba de Browserless con un captcha de verdad (Chedraui), usando un ticket que ya está facturado."""
import datetime as dt
import http.server
import json
import threading
from types import SimpleNamespace

import pytest
from test_captcha_en_browserless import browserless, remoto  # noqa: F401

from backend import prueba_captcha as P, worker
from facturador import motor

PAGINA = """<html><body><input id="folio"><img id="cap" width=80 height=30 src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">
<input id="codigo"><button id="sig" onclick="fetch('/codigo?'+codigo.value);document.getElementById('r').textContent =
 codigo.value === 'AB12' ? 'Error: este ticket ya fue facturado' : 'El código es incorrecto'">Seguir</button><div id="r"></div>
<button id="emitir" onclick="fetch('/emitida')">Facturar</button></body></html>"""
RECETA = """nombre: x
estado: borrador
pasos:
  - ir: %s
  - llenar: {"#folio": "{ticket.folio}"}
  - captcha_usuario: {imagen: "#cap", campo: "#codigo"}
  - clic: "#sig"
  - esperar: 1
  - error_si_texto: ["Error:[^.]*"]
emitir:
  - clic: "#emitir"
"""


@pytest.fixture
def portal(tmp_path):
    class H(http.server.BaseHTTPRequestHandler):
        visto = []

        def do_GET(self):
            H.visto.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGINA.encode())

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (tmp_path / "x.yaml").write_text(RECETA % f"http://127.0.0.1:{srv.server_address[1]}/", encoding="utf-8")
    yield SimpleNamespace(recetas=tmp_path, visto=H.visto)
    srv.shutdown()


class Conn:
    def __init__(self, estado="facturado", factura=True):
        self.t = {"id": "t", "user_id": "u", "perfil_id": "p", "estado": estado, "mensaje": "factura lista", "comercio_clave": "x",
                  "uso_cfdi": "G03", "datos": {"folio": "1", "total": 18}}
        self.factura, self.escrito = factura, []

    def execute(self, q, a=None):
        q = " ".join(q.split())
        if q.startswith("update"):
            self.escrito.append((q, a))
        fila = (self.t if "from tickets" in q else ({"ok": 1} if self.factura else None) if "from facturas" in q else
                {"clave": "x", "receta": "x", "variables": {}} if "from comercios" in q else
                {"id": "p", "rfc": "XAXX010101000", "nombre": "PRUEBA PRUEBA", "cp": "01000", "regimen": "616", "correo": "a@b.mx"})
        return SimpleNamespace(fetchone=lambda: fila)


def _persona(monkeypatch, codigo):
    tiempos = []

    def fabrica(conn, almacen, t, espera_max=180):
        assert worker.usuario_presente(t)
        tiempos.append(espera_max)
        return lambda png, *a, **k: codigo
    monkeypatch.setattr(worker, "pedir_captcha_factory", fabrica)
    return tiempos


def test_el_portal_acepta_el_codigo_en_browserless(portal, browserless, monkeypatch):  # noqa: F811
    monkeypatch.delenv("BROWSERLESS_SEGUNDOS")          # plan gratis
    tiempos, conn = _persona(monkeypatch, "AB12"), Conn()
    r = P.correr(conn, None, {"ticket": "t"}, portal.recetas)
    assert r["ok"] and r["en_browserless"] and r["codigo_escrito"] and "ya fue facturado" in r["mensaje"], r
    assert 40 < tiempos[0] <= 85                        # cabe en la sesión de 2 minutos
    assert "/codigo?AB12" in portal.visto and "/emitida" not in portal.visto
    q, a = conn.escrito[-1]                             # el ticket queda igual: mismo mensaje y sin tocar su estado
    assert a == ("factura lista", "t") and not any("estado =" in q for q, _ in conn.escrito)


def test_si_no_contesta_no_cuenta_como_bien(portal, browserless, monkeypatch):  # noqa: F811
    _persona(monkeypatch, None)
    r = P.correr(Conn(), None, {"ticket": "t"}, portal.recetas)
    assert not r["ok"] and r["codigo_mostrado"] and not r["codigo_escrito"] and "/emitida" not in portal.visto


@pytest.mark.parametrize("conn", [Conn(estado="en_cola"), Conn(factura=False)])
def test_solo_con_tickets_ya_facturados(conn, monkeypatch):
    monkeypatch.setattr(motor, "_facturar", lambda *a, **k: pytest.fail("no debió abrir el portal"))
    assert "ya tiene su factura" in P.correr(conn, None, {"ticket": "t"}, None)["motivo"]


def test_se_corre_una_vez_y_no_si_es_vieja():
    def con(v):
        return P.pedida(SimpleNamespace(execute=lambda q, a: SimpleNamespace(fetchone=lambda: v and {"valor": json.dumps(v)})))
    ahora, vieja = P._ahora(), (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=11)).isoformat()
    assert con({"ticket": "t", "pedida": ahora}) and not con(None)
    assert not con({"ticket": "t", "pedida": vieja}) and not con({"ticket": "t", "pedida": ahora, "empezo": ahora})
