"""30/dic/2026 (Costco): el bot se quedó 5 minutos esperando que alguien resolviera la insignia «protegido por reCAPTCHA», que
no tiene nada que resolver, y además iba a escribir el número del cajero en lugar del número de ticket."""
import json
import re
from pathlib import Path

import pytest

from backend import worker
from facturador import celular, motor, vivo

BASE = "https://www.recaptcha.net/recaptcha/api2/"


class Marco:
    def __init__(self, url, ancho, alto, insignia=False):
        self.url, self._caja, self._insignia = url, {"x": 900, "y": 600, "width": ancho, "height": alto}, insignia

    def frame_element(self): return self
    def evaluate(self, js): return self._insignia
    def bounding_box(self): return self._caja
    def is_visible(self): return True
    def query_selector(self, s): return None


class Pagina:
    viewport_size = {"width": 1280, "height": 720}

    def __init__(self, *marcos):
        self.main_frame = Marco("https://tienda.mx", 1280, 720)
        self.frames = [self.main_frame, *marcos]

    def eval_on_selector_all(self, *a): return False
    def inner_text(self, s): return "Facturación"
    def evaluate(self, js): return False


INVISIBLE = Marco(BASE + "anchor?ar=1&k=x&hl=es&size=invisible&cb=1", 256, 60)


def test_la_insignia_no_es_una_verificacion():
    assert vivo.detectar(Pagina(INVISIBLE)) is None
    assert vivo.detectar(Pagina(Marco(BASE + "anchor?ar=1&k=x", 256, 60, insignia=True))) is None


def test_la_casilla_y_el_reto_si_se_detectan():
    assert vivo.detectar(Pagina(Marco(BASE + "anchor?ar=1&size=normal", 304, 78)))["caja"]["width"] == 304
    # la versión invisible también puede abrir el reto de imágenes: ese lo resuelve una persona
    assert vivo.detectar(Pagina(INVISIBLE, Marco(BASE + "bframe?hl=es&k=x", 400, 580)))["caja"]["height"] == 580


COSTCO = motor.cargar_receta(Path(motor.__file__).parent / "recetas" / "costco.yaml")
NUMERO = "12345678901230261729"


@pytest.mark.parametrize("ticket", [
    {"folio": "900139", "codigos_barras": [NUMERO]},
    {"folio": "900139", "texto": f"CAJERO:900139\n{NUMERO}\n12/30/26"},
    {"folio": NUMERO, "codigos_barras": ["1" * 20]}])
def test_el_numero_de_ticket_es_el_del_codigo_de_barras(ticket):
    assert motor.folio_del_patron(COSTCO, ticket) == NUMERO


def test_sin_patron_o_sin_ese_numero_no_se_toca_el_folio():
    assert motor.folio_del_patron({}, {"codigos_barras": [NUMERO]}) is None
    assert motor.folio_del_patron(None, {}) is None
    assert motor.folio_del_patron(COSTCO, {"folio": "900139", "texto": "1" * 25}) is None


NO_VALIDO = "Facturación\nNo se pudo validar el captcha, intenta de nuevo.\nRegresar"


def _res(texto, estado="incompleta", fase="preparar"):
    r = motor.Resultado(estado=estado, receta="agente")
    r.fase, r.datos["texto_pagina"] = fase, texto
    return r


def test_captcha_invisible_rechazado():
    si = worker.captcha_invisible_rechazado
    assert si(_res(NO_VALIDO), {"modo": "auto"}) and si(_res(NO_VALIDO, "rechazado"), None)
    assert not si(_res(NO_VALIDO), {"modo": "asistido"})            # código de imagen: lo vuelve a escribir la persona
    assert not si(_res(NO_VALIDO, fase="emitir"), None) and not si(_res(NO_VALIDO, "emitido"), None)
    assert not si(_res("Los datos no corresponden"), None) and not si(_res(None), None)


class Conn:
    def __init__(self): self.sql = []

    def execute(self, sql, p=()):
        self.sql.append((sql, p))
        return self


@pytest.fixture
def al_celular(monkeypatch):
    """Corre verificacion_al_celular de verdad hasta `terminar`; devuelve (estado, espera, avisos, conn)."""
    def correr(fijo, n=0):
        avisos, fin, conn = [], [], Conn()
        monkeypatch.setattr(worker.avisos, "avisar_usuario", lambda *a, **k: avisos.append(a))
        monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, m=None, cap=None, reintentar_en=None:
                            fin.append((estado, reintentar_en)) or estado)
        d = {"portal": "www3.costco.com.mx/facturacion", "folio": NUMERO, "total": 310}
        if n:
            d["reintentos_captcha"] = {"n": n}
        worker.verificacion_al_celular(conn, {"id": 1, "datos": d}, "w", {"clave": "costco", "receta": "costco"}, {}, "x", fijo=fijo)
        return (*fin[0], avisos, conn)
    return correr


def test_se_reintenta_solo_con_el_boton_a_la_mano(al_celular):
    estado, espera, avisos, conn = al_celular(False)
    assert (estado, espera) == ("error", worker.ESPERAS_CAPTCHA[0]) and not avisos
    assert any("en_celular" in str(p) and "https://www3.costco.com.mx/facturacion" in str(p) for _, p in conn.sql)
    assert not any("modo = 'celular'" in q for q, _ in conn.sql)            # el siguiente ticket se intenta solo
    # la fila no vuelve a tomar un ticket con 5 intentos: estas vueltas no cuentan
    assert any("intentos = greatest(intentos - 1, 0)" in q and "reintentos_captcha" in q for q, _ in conn.sql)


def test_despues_de_cuatro_reintentos_se_le_pide_a_la_persona(al_celular):
    estado, espera, avisos, _ = al_celular(False, n=len(worker.ESPERAS_CAPTCHA))
    assert (estado, espera) == ("requiere_usuario", None) and len(avisos) == 1


def test_si_una_persona_ya_lo_intento_no_se_insiste(al_celular):
    estado, _, avisos, conn = al_celular(True)
    assert estado == "requiere_usuario" and avisos and any("modo = 'celular'" in q for q, _ in conn.sql)


def test_datos_para_copiar_como_los_pide_el_portal():
    filas = celular.datos_para_copiar({"folio": NUMERO, "total": 310.0, "fecha": "2026-12-30"}, {"rfc": "XAXX010101000"}, "costco")
    assert filas[:2] == [["Ticket / Orden", NUMERO], ["Total pagado", "310.00"]]
    assert "Total" not in dict(filas) and "Folio" not in dict(filas) and dict(filas)["RFC"] == "XAXX010101000"


def test_guion_del_celular_llena_la_primera_pantalla():
    g = celular.guion("costco", {"folio": NUMERO, "total": 1234.5}, {"rfc": "XAXX010101000"})
    assert [p.get("valor") for p in g["pasos"]] == [NUMERO, "$1,234.50", "XAXX010101000", None]
    assert g["parcial"] and g["pasos"][-1]["accion"] == "alto"          # «Continuar» lo toca la persona
    assert not g["exito"]      # no se conoce el texto final: no se marca facturado solo


# Como el portal: el total tiene máscara de pesos (pone «$0.00» al entrar y recorre los dígitos al teclear)
PORTAL = """<!doctype html><meta charset=utf-8><body><div hidden><button>Continuar</button></div>
<p style="height:300px">Costco</p><input id=buscar placeholder=Buscar><input id=ticket name=_x_ticket><input id=monto name=_x_monto><input id=rfc name=_x_rfc>
<button id=borrar>Borrar</button><button id=sigue onclick="tocado=1"><i></i> Continuar</button><script>var tocado=0;
const solo=v=>'$'+(Number(v.replace(/\\D/g,''))/100).toLocaleString('en-US',{minimumFractionDigits:2});
monto.addEventListener('focus',()=>{monto.value=solo(monto.value)});monto.addEventListener('blur',()=>{monto.value=solo(monto.value)});
</script>"""
SIGUIENTE = "<!doctype html><meta charset=utf-8><body><input id=correo><button id=b onclick='tocado=1'>Continuar</button><script>var tocado=0</script>"


@pytest.fixture(scope="module")
def pagina():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b.new_page(viewport={"width": 390, "height": 760})
        b.close()


def _llenador():
    app = (Path(__file__).resolve().parents[2] / "app.js").read_text(encoding="utf-8")
    return re.search(r"^function llenadorPortal\(G, desde\) \{.*?^\}", app, re.S | re.M).group(0)


def test_la_app_llena_y_la_persona_toca_continuar(pagina):
    g = celular.guion("costco", {"folio": NUMERO, "total": 310.0}, {"rfc": "XAXX010101000"})
    pagina.set_content(PORTAL)
    pagina.evaluate(f"({_llenador()})({json.dumps(g)}, 0)")
    pagina.wait_for_function("window.__fx.estado === 'listo_para_facturar'")
    assert [pagina.input_value(f"#{i}") for i in ("ticket", "monto", "rfc", "buscar")] == [NUMERO, "$310.00", "XAXX010101000", ""]
    assert pagina.evaluate("tocado") == 0 and "toca «Continuar»" in pagina.inner_text("#__fxAviso")
    pagina.click("#sigue")
    assert pagina.evaluate("tocado") == 1 and pagina.locator("#__fxAviso").count() == 0


def test_en_la_pantalla_que_no_conocemos_no_estorba(pagina):
    g = celular.guion("costco", {"folio": NUMERO, "total": 310.0}, {"rfc": "XAXX010101000"})
    pagina.set_content(SIGUIENTE)
    pagina.evaluate("window.__fx = undefined")
    pagina.evaluate(f"({_llenador()})({json.dumps(g)}, 3)")
    pagina.wait_for_function("window.__fx.estado === 'listo_para_facturar'", timeout=8000)
    assert pagina.locator("#__fxAviso").count() == 0 and pagina.input_value("#correo") == "" and pagina.evaluate("tocado") == 0
