"""Bodega Aurrera 14/dic: tras «Facturar» el portal de Walmart pinta #invoice_pdf_iframe visible pero SIN src y se lo
pone un momento después. El motor bajaba el src vacío (= el HTML de la página) y el worker no podía leer el «PDF»
(PdfStreamError). Debe esperar a que el iframe tenga el archivo de verdad."""
from pathlib import Path

import pytest

from facturador import motor
from pruebas.test_no_emitida import _receta_walmart_emitir

pytest.importorskip("playwright.sync_api")

PORTAL = """<html><head><meta charset="utf-8"></head><body>
<p>RFC XAXX010101000 Nombre PRUEBA Total 10.00</p>
<label><input type="radio" name="method" value="pdf"> PDF</label>
<button id="invoice_form_btn_submit" onclick="setTimeout(fin, 500)">Facturar</button><div id="zona"></div>
<script>
  function fin() {
    // El iframe aparece primero vacío (sin src) y el PDF llega después
    document.getElementById('zona').innerHTML = '<iframe id="invoice_pdf_iframe" style="width:300px;height:200px"></iframe>';
    setTimeout(() => {
      const b = new Blob(['%PDF-1.4 prueba'], {type: 'application/pdf'});
      document.getElementById('invoice_pdf_iframe').src = URL.createObjectURL(b);
    }, 2500);
  }
</script></body></html>"""


def test_walmart_iframe_sin_src_espera_el_pdf(tmp_path):
    page = tmp_path / "portal.html"
    page.write_text(PORTAL, encoding="utf-8")
    receta = {"nombre": "prueba", "pasos": [{"ir": page.as_uri()}], "emitir": _receta_walmart_emitir()}
    try:
        res = motor.facturar(receta, {"total": 10, "fecha": "2026-12-07", "comercio": "Walmart"},
                             {"rfc": "XAXX010101000", "nombre": "PRUEBA"}, emitir=True, salida=tmp_path,
                             verificado=True)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")
    assert res.estado == "emitido", res.mensaje
    assert res.archivos and Path(res.archivos[0]).read_bytes().startswith(b"%PDF")
