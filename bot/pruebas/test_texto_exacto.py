"""«texto=Siguiente» debe tocar el botón «Siguiente», no un párrafo que contenga «siguientes» (Cinemex, 13/dic)."""
from playwright.sync_api import sync_playwright

from facturador import motor

HTML = """<main><p>Verifique que los siguientes datos son correctos antes de seguir.</p>
<span class="btn" onclick="document.body.dataset.ok='si'"><i></i> Siguiente</span></main>"""


def test_prefiere_texto_exacto():
    with sync_playwright() as p:
        nav = p.chromium.launch()
        page = nav.new_page()
        page.set_content(HTML)
        motor.localizar(page, "texto=Siguiente").click()
        assert page.evaluate("document.body.dataset.ok") == "si"
        nav.close()


def test_sin_exacto_usa_el_que_lo_contiene():
    with sync_playwright() as p:
        nav = p.chromium.launch()
        page = nav.new_page()
        page.set_content("<button onclick=\"document.body.dataset.ok='si'\">Buscar factura</button>")
        motor.localizar(page, "texto=Buscar").click()
        assert page.evaluate("document.body.dataset.ok") == "si"
        nav.close()


def test_bitacora_dice_en_que_se_hizo_clic():
    res = motor.Resultado(estado="", receta="prueba")
    with sync_playwright() as p:
        nav = p.chromium.launch()
        page = nav.new_page()
        page.set_content("<p>Verifique que los siguientes datos</p>")
        motor._clic(page, "texto=Siguiente", {}, res)
        nav.close()
    assert any("no parece botón" in x for x in res.bitacora)
