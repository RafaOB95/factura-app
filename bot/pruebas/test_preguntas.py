"""Preguntas al usuario: formulario local con un campo de texto vacío y una lista."""
import pytest
from pathlib import Path

pw = pytest.importorskip("playwright.sync_api")
from facturador import motor

FORM = """<html><body><table>
<tr><td>Calle</td><td><input id="txtCalle"></td></tr>
<tr><td>Colonia</td><td><select id="ddlColonia"><option value="">-- Selecciona --</option>
  <option value="10">Florida</option><option value="11">Guadalupe Inn</option></select></td></tr>
<tr><td>Correo</td><td><input id="txtEmail" type="email"></td></tr>
<tr><td>Num. Int.</td><td><input id="txtNumInt"></td></tr>
</table></body></html>"""


@pytest.fixture
def pagina():
    try:
        with pw.sync_playwright() as p:
            nav = p.chromium.launch()
            page = nav.new_page()
            page.set_content(FORM)
            yield page
            nav.close()
    except Exception as e:  # sin navegador instalado
        pytest.skip(f"sin chromium: {e}")


def test_pregunta_vacios_con_opciones(pagina):
    vistas = {}

    def preguntar(motivo, campos, png):
        vistas.update({c["sel"]: c for c in campos})
        return {"#txtCalle": "Av. Siempre Viva 1", "#ddlColonia": "11", "#txtNumInt": ""}

    ctx = {"_preguntar": preguntar, "_respuestas": {}}
    res = motor.Resultado(estado="error", receta="x")
    motor.ejecutar_paso(pagina, {"completar_vacios": {"ancla": "#txtCalle", "motivo": "domicilio"}}, ctx, res, Path("/tmp"))
    assert set(vistas) == {"#txtCalle", "#ddlColonia", "#txtNumInt"}       # el correo no se pregunta
    assert vistas["#txtCalle"]["etiqueta"] == "Calle"
    assert vistas["#ddlColonia"]["opciones"] == [["10", "Florida"], ["11", "Guadalupe Inn"]]
    assert pagina.input_value("#txtCalle") == "Av. Siempre Viva 1"
    assert pagina.eval_on_selector("#ddlColonia", "e => e.value") == "11"


def test_respuestas_previas_no_vuelven_a_preguntar(pagina):
    def preguntar(*a):
        raise AssertionError("no debía preguntar")

    ctx = {"_preguntar": preguntar, "_respuestas": {"#txtCalle": "X 1", "#ddlColonia": "10", "#txtNumInt": ""}}
    res = motor.Resultado(estado="error", receta="x")
    motor.ejecutar_paso(pagina, {"completar_vacios": {"ancla": "#txtCalle"}}, ctx, res, Path("/tmp"))
    assert pagina.input_value("#txtCalle") == "X 1"


def test_opcion_que_no_existe_se_pregunta_con_la_lista(pagina):
    vistas = []

    def preguntar(motivo, campos, png):
        vistas.extend(campos)
        return {"#ddlColonia": "10"}

    ctx = {"_preguntar": preguntar, "_respuestas": {}, "perfil": {"colonia": "Del Valle"}}
    res = motor.Resultado(estado="error", receta="x")
    import time as _t
    orig, motor.time.sleep = motor.time.sleep, lambda s: None   # no esperar los 15 s del combo
    try:
        t0 = _t.time
        motor._ejecutar_accion(pagina, {"seleccionar": {"#ddlColonia": "{perfil.colonia}"}}, ctx, res, Path("/tmp"))
    finally:
        motor.time.sleep = orig
    assert vistas[0]["opciones"][0] == ["10", "Florida"]
    assert pagina.eval_on_selector("#ddlColonia", "e => e.value") == "10"


def test_sin_quien_responda_requiere_usuario(pagina):
    res = motor.Resultado(estado="error", receta="x")
    with pytest.raises(motor.RequiereUsuario):
        motor.ejecutar_paso(pagina, {"completar_vacios": {"ancla": "#txtCalle"}}, {"_respuestas": {}}, res, Path("/tmp"))


def test_lo_guardado_en_el_perfil_sirve_en_otro_portal(pagina):
    """Otro usuario, otro ticket: si su perfil ya tiene calle y colonia, no se le pregunta (la colonia se busca por texto)."""
    guardado = {}

    def preguntar(motivo, campos, png):
        assert [c["etiqueta"] for c in campos] == ["Num. Int."]   # solo lo que no sabemos
        return {"#txtNumInt": "3"}

    ctx = {"_preguntar": preguntar, "_respuestas": {}, "_guardar_perfil": guardado.update,
           "perfil": {"calle": "Insurgentes 100", "colonia": "Guadalupe Inn"}}
    res = motor.Resultado(estado="error", receta="x")
    motor.ejecutar_paso(pagina, {"completar_vacios": {"ancla": "#txtCalle"}}, ctx, res, Path("/tmp"))
    assert pagina.input_value("#txtCalle") == "Insurgentes 100"
    assert pagina.eval_on_selector("#ddlColonia", "e => e.value") == "11"
    assert guardado == {"num_int": "3"}


def test_respuesta_se_guarda_en_el_perfil_con_texto_de_la_opcion(pagina):
    guardado = {}
    ctx = {"_preguntar": lambda m, c, p: {"#txtCalle": "Reforma 1", "#ddlColonia": "10", "#txtNumInt": ""},
           "_respuestas": {}, "_guardar_perfil": guardado.update, "perfil": {}}
    res = motor.Resultado(estado="error", receta="x")
    motor.ejecutar_paso(pagina, {"completar_vacios": {"ancla": "#txtCalle"}}, ctx, res, Path("/tmp"))
    assert guardado == {"calle": "Reforma 1", "colonia": "Florida"}


def test_condicion_js_con_pagina_a_medias_no_truena(pagina):
    """Mientras el portal recarga, una condición que lee algo inexistente cuenta como 'todavía no'."""
    assert motor._js_seguro(pagina, "document.getElementById('noexiste').innerText.length > 0") is False
    assert motor._js_seguro(pagina, "!!document.getElementById('txtCalle')") is True


def test_llenar_no_toca_un_campo_que_ya_tiene_el_dato(pagina):
    pagina.fill("#txtCalle", "Reforma 1")
    pagina.evaluate("document.getElementById('txtCalle').addEventListener('change', () => window.cambio = true)")
    res = motor.Resultado(estado="error", receta="x")
    motor.ejecutar_paso(pagina, {"llenar": {"#txtCalle": "{perfil.calle}"}}, {"perfil": {"calle": "Reforma 1"}}, res, Path("/tmp"))
    assert not pagina.evaluate("!!window.cambio") and any("ya tenía" in b for b in res.bitacora)
    motor.ejecutar_paso(pagina, {"llenar": {"#txtCalle": "{perfil.calle}"}}, {"perfil": {"calle": "Otra 2"}}, res, Path("/tmp"))
    assert pagina.input_value("#txtCalle") == "Otra 2"
