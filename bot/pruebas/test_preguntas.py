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
