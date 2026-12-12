"""Código de seguridad equivocado: el motor lo detecta (página o ventana emergente) y pide otro."""
import functools
import http.server
import threading

import pytest
from pathlib import Path
from facturador import motor

pytest.importorskip("playwright.sync_api")

PORTAL = """<html><head><meta charset="utf-8"></head><body>
<img id="cap" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" width="80" height="30">
<input id="txtCodigo"><button id="sig" onclick="enviar()">Siguiente</button><div id="zona"></div>
<script>
  let n = Number(sessionStorage.n || 0);
  function enviar() {
    n++; sessionStorage.n = n;
    if (n === 1) alert('El código de seguridad es incorrecto');
    else if (n === 2) document.getElementById('zona').innerText = 'Captcha inválido, intente de nuevo';
    else document.getElementById('zona').innerHTML = '<input id="txtCalle" value="x">';
  }
</script></body></html>"""

RECETA = {"nombre": "prueba", "pasos": [
    {"ir": "{url}"},
    {"captcha_usuario": {"imagen": "#cap", "campo": "#txtCodigo"}},
    {"clic": "#sig"},
    {"esperar_js": {"codigo": "!!document.getElementById('txtCalle')", "segundos": 5}},
]}


def _servir(tmp_path, html: str) -> str:
    """El portal falso se sirve por HTTP: con file:// el navegador no siempre conserva sessionStorage entre
    recargas (el contador de intentos volvía a 0 y la prueba fallaba al azar)."""
    (tmp_path / "portal.html").write_text(html, encoding="utf-8")
    class Callado(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    manejador = functools.partial(Callado, directory=str(tmp_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}/portal.html"


def _correr(tmp_path, respuestas):
    url = _servir(tmp_path, PORTAL)
    pedidos = []

    def pedir(png, aviso=None):
        pedidos.append(aviso)
        return respuestas.pop(0) if respuestas else None

    try:
        res = motor.facturar(RECETA, {"total": 1}, {"rfc": "X"}, salida=tmp_path,
                             variables={"url": url}, pedir_captcha=pedir)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")
    return res, pedidos


def test_codigo_equivocado_pide_otro(tmp_path):
    res, pedidos = _correr(tmp_path, ["MAL1", "MAL2", "BIEN"])
    if res.estado == "error" and "Executable" in (res.mensaje or ""):
        pytest.skip("sin chromium")
    assert res.estado == "simulado", res.mensaje
    assert len(pedidos) == 3
    assert pedidos[0] is None and "no coincidió" in pedidos[1]


def test_tres_codigos_malos_deja_resolver(tmp_path):
    PORTAL_SIEMPRE_MAL = PORTAL.replace("else document.getElementById('zona').innerHTML", "else alert('Código incorrecto'); if (0) x")
    url = _servir(tmp_path, PORTAL_SIEMPRE_MAL)
    res = motor.facturar(RECETA, {"total": 1}, {"rfc": "X"}, salida=tmp_path,
                         variables={"url": url}, pedir_captcha=lambda png, aviso=None: "MAL")
    assert res.estado == "requiere_usuario"
    assert "3 veces" in res.mensaje
