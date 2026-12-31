"""30/dic/2026 (Costco): el bot se quedó 5 minutos esperando que alguien resolviera la insignia «protegido por reCAPTCHA», que
no tiene nada que resolver, y además iba a escribir el número del cajero en lugar del número de ticket."""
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


PAGINA_COSTCO = """<body><a role=tab href=# onclick="g.hidden=true;r.hidden=false">Reenvío</a>
<div id=g><label>Ticket / Orden<input></label><button>Continuar</button></div>
<div id=r hidden><label>Ticket / Orden<input id=t></label><label>Membresía<input id=m></label>
<label>Correo Electrónico<input id=c></label><label>Confirmación de Correo<input id=c2></label>
<button onclick="r.innerHTML = [t.value,m.value,c.value,c2.value].join('|') == '%s' ? '%s' : 'Los datos no corresponden'">Continuar</button></div>"""


@pytest.mark.parametrize("respuesta,estado", [("Factura enviada", "recuperado"),
                                              ("No se pudo validar el captcha, intenta de nuevo.", "error")])
def test_pide_el_reenvio_de_una_factura_que_ya_existe(tmp_path, monkeypatch, respuesta, estado):
    pytest.importorskip("playwright.sync_api")
    pagina = tmp_path / "costco.html"
    pagina.write_text(PAGINA_COSTCO % (f"{NUMERO}|900012345678|b@x.mx|b@x.mx", respuesta), encoding="utf-8")
    pasos = [{"ir": pagina.as_uri()}, *[p for p in COSTCO["recuperar"] if "ir" not in p and "esperar" not in p]]
    try:
        res = motor.recuperar({**COSTCO, "recuperar": pasos}, {"folio": NUMERO, "membresia": "0000900012345678"},
                              {"correo": "b@x.mx", "nombre": "A B C"}, salida=tmp_path)
    except Exception as e:
        if "Executable doesn't exist" in str(e):
            pytest.skip("sin navegador")
        raise
    assert res.estado == estado, res.mensaje
    assert not res.archivos


def test_datos_para_copiar_como_los_pide_el_portal():
    filas = celular.datos_para_copiar({"folio": NUMERO, "total": 310.0, "fecha": "2026-12-30"}, {"rfc": "XAXX010101000"}, "costco")
    assert filas[:2] == [["Ticket / Orden", NUMERO], ["Total pagado", "310.00"]]
    assert "Total" not in dict(filas) and "Folio" not in dict(filas) and dict(filas)["RFC"] == "XAXX010101000"
