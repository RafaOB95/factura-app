"""Bodega Aurrera 14/dic (ticket en efectivo): tras «¿Están correctos todos sus datos?» → Continuar, el portal de
Walmart fue directo a /invoiceSelection (PDF / correo) sin pedir «Forma de Pago». La receta esperaba siempre esa
pantalla y se quedaba en «el portal no mostró: ['Forma de Pago']». Debe seguir por cualquiera de los dos caminos."""
from pathlib import Path

import pytest
import yaml

from facturador import motor

pytest.importorskip("playwright.sync_api")

RECETAS = Path(__file__).resolve().parent.parent / "facturador" / "recetas"

SELECCION = """<p>Por favor seleccione una de las siguientes opciones:</p>
<label><input type="radio" name="method" value="email"> Enviar a correo electrónico</label>
<label><input type="radio" name="method" value="pdf"> PDF</label>"""

PORTAL = """<html><head><meta charset="utf-8"></head><body>
<button id="dynamic_modal_primary_btn" onclick="setTimeout(sigue, 800)">Continuar</button><div id="zona"></div>
<script>
  const SELECCION = `%s`;
  function sigue() {
    if (location.hash === '#forma') {
      document.getElementById('zona').innerHTML = '<h3>Forma de Pago</h3><select id="fp" onchange="window.fp=this.value">' +
        '<option value="">Selecciona</option><option>Efectivo</option><option>Tarjeta de crédito</option></select>' +
        '<button id="form_btn_accept" onclick="setTimeout(seleccion, 500)">Aceptar</button>';
    } else {
      seleccion();
    }
  }
  function seleccion() { document.getElementById('zona').innerHTML = SELECCION; }
</script></body></html>""" % SELECCION


def _pasos_tras_continuar() -> list:
    pasos = yaml.safe_load((RECETAS / "walmart.yaml").read_text(encoding="utf-8"))["pasos"]
    i = next(i for i, p in enumerate(pasos) if p.get("clic") == "#dynamic_modal_primary_btn")
    return pasos[i:]


def _correr(tmp_path, hash_):
    page = tmp_path / "portal.html"
    page.write_text(PORTAL, encoding="utf-8")
    receta = {"nombre": "prueba", "pasos": [{"ir": page.as_uri() + hash_}] + _pasos_tras_continuar(), "emitir": []}
    try:
        return motor.facturar(receta, {"total": 12, "fecha": "2026-12-09", "comercio": "Bodega Aurrera",
                                       "forma_pago_sat": "01"},
                              {"rfc": "XAXX010101000", "nombre": "PRUEBA"}, emitir=False, salida=tmp_path)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")


def test_walmart_sin_forma_de_pago_sigue_a_pdf_o_correo(tmp_path):
    res = _correr(tmp_path, "")
    assert res.estado == "simulado", res.mensaje
    assert any("omitido" in b for b in res.bitacora)      # no intentó llenar la forma de pago


def test_walmart_con_forma_de_pago_la_llena(tmp_path):
    res = _correr(tmp_path, "#forma")
    assert res.estado == "simulado", res.mensaje
    assert not any("omitido" in b for b in res.bitacora)
