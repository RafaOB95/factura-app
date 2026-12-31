"""31/dic/2026: Browserless como navegador de apoyo. Apagado por omisión, sin resolver captchas ni disfrazar al bot, y sin
las dos fallas de la primera versión: la factura se bajaba VACÍA y la sesión de 2 minutos se podía cortar al emitir."""
import http.server
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from facturador import motor, navegador

LLAVE = "llave+muy/secreta="
RECETA = {"usa_browserless": True}


@pytest.fixture
def llave(monkeypatch):
    monkeypatch.setenv("BROWSERLESS_TOKEN", LLAVE)
    monkeypatch.delenv("BROWSERLESS_SEGUNDOS", raising=False)
    monkeypatch.delenv("BROWSERLESS_HOST", raising=False)


def test_apagado_por_omision(monkeypatch, llave):
    assert not navegador.toca_remoto({}, False)                       # la receta no lo pide
    monkeypatch.delenv("BROWSERLESS_TOKEN")
    assert not navegador.toca_remoto(RECETA, False)                   # no hay llave


def test_no_resuelve_captchas_ni_se_disfraza(llave):
    url = navegador.direccion().lower()
    for no in ("captcha", "stealth", "proxy", "residential", "unblock"):
        assert no not in url
    assert "/chromium/playwright?" in url and "timeout=120000" in url


def test_el_plan_gratis_no_emite(monkeypatch, llave):
    assert navegador.toca_remoto(RECETA, emitir=False) and not navegador.toca_remoto(RECETA, emitir=True)
    monkeypatch.setenv("BROWSERLESS_SEGUNDOS", "900")
    assert navegador.toca_remoto(RECETA, emitir=True)


def test_la_llave_no_sale_en_los_errores(llave):
    t = navegador.sin_llave(f"WebSocket error: {navegador.direccion()} 401\nllave {LLAVE}")
    assert LLAVE not in t and "secreta" not in t and "***" in t


class Portal(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        if self.path == "/factura.xml":
            self.send_header("Content-Disposition", "attachment; filename=factura.xml")
        else:
            self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<cfdi/>" if self.path == "/factura.xml" else b"<a id=a href=/factura.xml>bajar</a>")

    def log_message(self, *a):
        pass


@pytest.fixture
def portal():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Portal)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_si_browserless_no_contesta_se_usa_el_del_servidor(monkeypatch, llave, portal, capsys):
    monkeypatch.setenv("BROWSERLESS_HOST", "ws://127.0.0.1:9")
    with sync_playwright() as p:
        nav, ctx = navegador.abrir(p, RECETA)
        page = ctx.new_page()
        page.goto(portal)
        assert page.evaluate("navigator.language") == "es-MX"
        nav.close()
    salida = capsys.readouterr().out
    assert "se usa el del servidor" in salida and "secreta" not in salida


def _remoto_en_otro_disco(puerto: int):
    """Navegador remoto de Playwright con su propio /tmp: lo que baja no está en nuestro disco."""
    import playwright
    base = Path(playwright.__file__).parent / "driver"
    orden = f"'{base}/node' '{base}/package/cli.js' run-server --host 127.0.0.1 --port {puerto} --path /chromium/playwright"
    if os.geteuid() == 0 and shutil.which("unshare"):
        orden = f"mount --make-rprivate / && mount -t tmpfs t /tmp && exec {orden}"
        return subprocess.Popen(["unshare", "-m", "bash", "-c", orden], stdout=subprocess.PIPE, text=True)
    return subprocess.Popen(["bash", "-c", f"exec {orden}"], stdout=subprocess.PIPE, text=True)


def test_baja_la_factura_completa(monkeypatch, llave, portal, tmp_path):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    r = _remoto_en_otro_disco(puerto)
    try:
        assert "Listening" in r.stdout.readline()
        time.sleep(0.3)
        monkeypatch.setenv("BROWSERLESS_HOST", f"ws://127.0.0.1:{puerto}")
        with sync_playwright() as p:
            nav = navegador._remoto(p)
            ctx = nav.new_context(accept_downloads=True, locale="es-MX")
            page = ctx.new_page()
            page.goto(portal)
            with page.expect_download() as d:
                page.click("#a")
            d.value.save_as(tmp_path / "f.xml")
            nav.close()
        assert (tmp_path / "f.xml").read_bytes() == b"<cfdi/>"
        res = navegador.probar([portal])
        assert res["ok"] and set(res["paginas"][portal]) == {"servidor", "browserless"}
    finally:
        r.kill()


def test_el_motor_pide_el_navegador_por_aqui():
    fuente = Path(motor.__file__).read_text(encoding="utf-8")
    assert fuente.count("navegador.abrir(") == 2 and "chromium.launch" not in fuente and "solveCaptchas" not in fuente
