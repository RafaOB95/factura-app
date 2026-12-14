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


OTRA_COSA = """<html><head><meta charset="utf-8"></head><body>
<label><input type="radio" name="method" value="pdf"> PDF</label>
<button id="invoice_form_btn_submit" onclick="fin()">Facturar</button><div id="zona"></div>
<script>
  function fin() {
    const b = new Blob(['<html>error del visor</html>'], {type: 'text/html'});
    document.getElementById('zona').innerHTML = '<iframe id="invoice_pdf_iframe" src="' + URL.createObjectURL(b) + '"></iframe>';
  }
</script></body></html>"""


def test_walmart_visor_con_otra_cosa_deja_rastro(tmp_path):
    """Walmart 14/dic: el visor trajo «otra cosa, no un PDF»; el diagnóstico debe decir qué trajo."""
    page = tmp_path / "portal.html"
    page.write_text(OTRA_COSA, encoding="utf-8")
    emitir = _receta_walmart_emitir()
    for paso in emitir:
        if "descargar" in paso:
            for spec in paso["descargar"].values():
                spec["segundos"] = 3
    receta = {"nombre": "prueba", "pasos": [{"ir": page.as_uri()}], "emitir": emitir}
    try:
        res = motor.facturar(receta, {"total": 12, "fecha": "2026-12-09", "comercio": "Bodega Aurrera"},
                             {"rfc": "XAXX010101000", "nombre": "PRUEBA"}, emitir=True, salida=tmp_path,
                             verificado=True)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")
    assert res.estado != "emitido"
    assert "{ticket." not in res.mensaje            # el nombre del archivo ya resuelto
    assert "otra cosa" in res.mensaje
    assert any(b.startswith("visor: src=blob") and "error del visor" in b for b in res.bitacora), res.bitacora
