"""Sanborns, 14/dic: el portal cambió («Tipo de RFC») y «Buscar» dejó de ser ion-button; el ticket de
restaurante trae el número de 20 dígitos y el lector se quedaba con el folio corto."""
from pathlib import Path

from playwright.sync_api import sync_playwright

import lector
from facturador import motor

RECETA = motor.cargar_receta(Path(__file__).parent.parent / "facturador/recetas/sanborns.yaml")

# Lo que mostró el portal el 14/dic tras escribir el RFC (texto de la página guardado en diagnosticos)
HTML = """<h3>(1) TU RFC</h3><p>Empieza con tu RFC: con él cargamos tus datos fiscales guardados.</p>
<label>TIPO DE RFC</label><label><input type=radio checked> Tengo RFC</label>
<div id="buscar-rfc"><input></div>
<button class="btn-buscar" onclick="document.body.dataset.ok='si'">Buscar</button>
<p>Busca tu RFC para continuar con los datos de tu factura.</p>"""


def _paso_buscar():
    return next(p for p in RECETA["pasos"] if "clic" in p and "Buscar" in str(p["clic"]))


def test_buscar_ya_no_exige_ion_button():
    res = motor.Resultado(estado="", receta="sanborns")
    with sync_playwright() as p:
        nav = p.chromium.launch()
        page = nav.new_page()
        page.set_content(HTML)
        motor._clic(page, _paso_buscar()["clic"], {}, res)
        assert page.evaluate("document.body.dataset.ok") == "si"
        nav.close()


def test_receta_usa_el_numero_largo_del_ticket():
    paso = next(p for p in RECETA["pasos"] if "escribir" in p and "input[name=idt0]" in p["escribir"])
    assert paso["escribir"]["input[name=idt0]"] == "{ticket.no_de_ticket}"


def test_lector_toma_numero_de_20_digitos():
    texto = "SANBORNS EST 101 MESA BA011 028-POS2 FOLIO 229036 00280101903600020794 TOTAL 188.00"
    assert lector.campos_sanborns(texto, None)["folio"] == "00280101903600020794"


def test_lector_prefiere_18_digitos():
    texto = "TICKET 123456789012345678 REF 00280101903600020794"
    assert lector.campos_sanborns(texto, None)["folio"] == "123456789012345678"
