"""30/dic/2026 (Costco): el bot se quedó 5 minutos esperando que alguien resolviera la insignia «protegido por reCAPTCHA», que
no tiene nada que resolver, y además iba a escribir el número del cajero en lugar del número de ticket."""
from pathlib import Path

import pytest

from facturador import motor, vivo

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
