"""30/dic/2026: la barra con los datos del ticket que la app pone encima del portal (navegador dentro de la app) y el
arranque de la app nativa con la última versión publicada."""
import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

RAIZ = Path(__file__).resolve().parents[2]
APP = (RAIZ / "app.js").read_text(encoding="utf-8")
BARRA = re.search(r"^function barraPortal\(datos\) \{.*?^\}", APP, re.S | re.M).group(0)
DATOS = [["Estacionamiento", "La Mexicana"], ["Ticket", "0000123"], ["Fecha", "2026-12-25"], ["Régimen", "612"],
         ["Nombre", "PRUEBA <b>\"X\"</b>"]]
PORTAL = """<!doctype html><meta charset=utf-8><style>div{color:red} button{display:none}</style>
<input id=ticket><input id=f1 placeholder="DD/MM/AAAA"><input id=f2 type=date><input id=f3 placeholder="AAAA-MM-DD">
<input id=fijo readonly><select id=reg><option value="">Elige<option value=601>601 General<option value=612>612 Actividades</select>
<input type=checkbox id=robot><script>window.vistos=[];ticket.addEventListener('input',e=>vistos.push(e.target.value))</script>"""


@pytest.fixture(scope="module")
def navegador():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def portal(navegador):
    page = navegador.new_page(viewport={"width": 390, "height": 760})
    page.set_content(PORTAL)
    # La sombra es cerrada para no mezclarse con el portal; aquí se abre para poder tocar los botones
    codigo = BARRA.replace('mode: "closed"', 'mode: "open"')
    page.evaluate(f"({codigo})({json.dumps(DATOS)})")
    page.evaluate(f"({codigo})({json.dumps(DATOS)})")      # al cambiar de página se inyecta otra vez: no se duplica
    yield page
    page.close()


def _texto(page):
    return page.evaluate("document.getElementById('__fxBarra').shadowRoot.textContent")


def _dato(page, nombre):
    return page.locator("#__fxBarra button", has_text=nombre).first


def test_toca_campo_y_dato_y_se_llena(portal):
    assert portal.locator("#__fxBarra").count() == 1
    portal.click("#ticket")
    _dato(portal, "Ticket").click()
    assert portal.input_value("#ticket") == "0000123" and portal.evaluate("vistos") == ["0000123"]   # el portal se entera
    assert portal.evaluate("document.activeElement.id") == "ticket"      # el campo no pierde el foco


def test_la_fecha_va_como_la_pide_cada_campo(portal):
    for campo, esperado in (("#f1", "25/12/2026"), ("#f2", "2026-12-25"), ("#f3", "2026-12-25")):
        portal.focus(campo)
        _dato(portal, "Fecha").click()
        assert portal.input_value(campo) == esperado


def test_listas_y_campos_que_no_se_pueden(portal):
    portal.focus("#reg")
    _dato(portal, "Régimen").click()
    assert portal.input_value("#reg") == "612"
    portal.focus("#fijo")
    _dato(portal, "Ticket").click()
    assert portal.input_value("#fijo") == "" and "a mano" in _texto(portal)


def test_los_datos_son_texto_y_nadie_marca_la_casilla(portal):
    assert '<b>"X"</b>' in _texto(portal)
    portal.focus("#robot")
    _dato(portal, "Ticket").click()
    assert not portal.is_checked("#robot")
    assert "captcha" not in BARRA.lower() and ".submit(" not in BARRA


def test_se_oculta_para_ver_el_portal(portal):
    portal.locator("#__fxBarra button", has_text="Ocultar").click()
    assert not _dato(portal, "Ticket").is_visible()
    portal.locator("#__fxBarra button", has_text="Mis datos").click()
    assert _dato(portal, "Ticket").is_visible()


# ---------------------------------------------------------------- arranque de la app nativa
RELLENO = "/*" + "x" * 21000 + "*/"
INDEX = ('<!doctype html><link rel="stylesheet" href="estilos.css"><body><main id="vista">{}</main>'
         '<script src="supabase.js"></script></body>')


def _abrir(navegador, publicada):
    """La app con su copia local; `publicada` es lo que contesta GitHub Pages (None = sin conexión)."""
    page = navegador.new_page()
    local = {"index.html": INDEX.format("copia").replace('<script src="supabase.js"></script>', '<script src="arranque.js"></script>'),
             "arranque.js": (RAIZ / "movil" / "arranque.js").read_text(encoding="utf-8"), "estilos.css": "",
             "supabase.js": "window.orden=['s']", "escaner.js": "orden.push('e')", "app.js": "orden.push('app copia')"}

    def responder(route):
        u = route.request.url
        nombre = u.rsplit("/", 1)[-1] or "index.html"
        fuente = publicada if "github.io" in u else local
        if fuente is None or nombre not in fuente:
            return route.abort() if fuente is None else route.fulfill(status=404, body="no")
        tipo = {"html": "text/html", "css": "text/css", "js": "text/javascript"}[nombre.rsplit(".", 1)[-1]]
        route.fulfill(body=fuente[nombre], content_type=tipo, headers={"Access-Control-Allow-Origin": "*"})
    page.route("**/*", responder)
    page.goto("https://app.prueba/index.html")
    page.wait_for_function("window.orden && orden.length === 3")
    r = page.evaluate("({orden, vista: document.getElementById('vista').innerText})")
    page.close()
    return r


NUEVA = {"index.html": INDEX.format("nueva"), "estilos.css": "a{}" * 500, "supabase.js": "window.orden=['s'];window.supabase={createClient(){}};" + RELLENO,
         "escaner.js": "orden.push('e')", "app.js": "orden.push('app nueva');//supabase.createClient(\n" + RELLENO}


def test_la_app_abre_con_la_version_publicada(navegador):
    assert _abrir(navegador, NUEVA) == {"orden": ["s", "e", "app nueva"], "vista": "nueva"}


@pytest.mark.parametrize("publicada", [
    None,                                                        # sin conexión
    {**NUEVA, "app.js": NUEVA["app.js"][:200]},                  # llegó cortada
    {**NUEVA, "app.js": NUEVA["app.js"] + "\nfunction ("},        # no es código válido
    {k: v for k, v in NUEVA.items() if k != "estilos.css"},      # publicación a medias
    {**NUEVA, "supabase.js": "throw new Error('x');" + RELLENO},  # la librería truena
])
def test_si_algo_falla_abre_con_la_copia(navegador, publicada):
    assert _abrir(navegador, publicada) == {"orden": ["s", "e", "app copia"], "vista": "copia"}


def test_la_pagina_real_pasa_la_revision_del_arranque():
    """Si index.html o app.js cambian de forma, la app nativa dejaría de actualizarse sin avisar."""
    assert 'id="vista"' in (RAIZ / "index.html").read_text(encoding="utf-8")
    assert "supabase.createClient(" in APP and len(APP) > 20000
    assert re.search(r'supabase\.js"></script>\s*<script src="escaner\.js"></script>\s*<script src="app\.js"></script>',
                     (RAIZ / "index.html").read_text(encoding="utf-8"))


def test_arranca_con_los_archivos_de_verdad(navegador):
    """La librería de Supabase no corría como texto y la app se quedaba en «Cargando…»."""
    real = {f: (RAIZ / f).read_text(encoding="utf-8") for f in ("index.html", "estilos.css", "supabase.js", "escaner.js", "app.js")}
    page = navegador.new_page(viewport={"width": 390, "height": 760})
    errores = []
    page.on("pageerror", lambda e: errores.append(str(e)))
    page.add_init_script("window.Capacitor = {isNativePlatform: () => true, Plugins: {}}")

    def responder(route):
        u = route.request.url
        nombre = u.split("?")[0].rsplit("/", 1)[-1]
        if "github.io" in u and nombre in real:
            return route.fulfill(body=real[nombre], headers={"Access-Control-Allow-Origin": "*"})
        if u.startswith("https://app.prueba/") and nombre == "index.html":
            return route.fulfill(body='<!doctype html><body><main id="vista">Cargando…</main><script src="arranque.js"></script>',
                                 content_type="text/html")
        if u.startswith("https://app.prueba/") and nombre == "arranque.js":
            return route.fulfill(body=(RAIZ / "movil" / "arranque.js").read_text(encoding="utf-8"), content_type="text/javascript")
        return route.abort()
    page.route("**/*", responder)
    page.goto("https://app.prueba/index.html")
    page.wait_for_function("window.__versionPublicada && !document.getElementById('vista').innerText.includes('Cargando')", timeout=15000)
    assert page.locator("input[type=email]").is_visible() and not errores      # la pantalla para entrar
    page.close()
