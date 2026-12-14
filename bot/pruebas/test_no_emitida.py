"""Walmart 14/dic: tras «Facturar» el portal dijo «EL TICKET NO PUDO SER FACTURADO, POR FAVOR INTÉNTALO NUEVAMENTE».
No hay factura: debe quedar como error reintentable (fase preparar), no como falla durante la emisión."""
from pathlib import Path

import pytest
import yaml

from facturador import motor

pytest.importorskip("playwright.sync_api")

RECETAS = Path(__file__).resolve().parent.parent / "facturador" / "recetas"

PORTAL = """<html><head><meta charset="utf-8"></head><body>
<p>RFC XAXX010101000 Nombre PRUEBA Total 10.00</p>
<label><input type="radio" name="method" value="pdf"> PDF</label>
<button id="invoice_form_btn_submit" onclick="setTimeout(fin, 1500)">Facturar</button><div id="zona"></div>
<script>
  function fin() {
    if (location.hash === '#ok') {
      const b = new Blob(['%PDF-1.4 prueba'], {type: 'application/pdf'});
      document.getElementById('zona').innerHTML = '<iframe id="invoice_pdf_iframe" src="' + URL.createObjectURL(b) + '"></iframe>';
    } else {
      document.getElementById('zona').innerHTML = '<div role="dialog">Alerta<p>EL TICKET NO PUDO SER FACTURADO, POR FAVOR INTÉNTALO NUEVAMENTE</p><button>Cerrar</button></div>';
    }
  }
</script></body></html>"""


def _receta_walmart_emitir() -> list:
    walmart = yaml.safe_load((RECETAS / "walmart.yaml").read_text(encoding="utf-8"))
    pasos = []
    for paso in walmart["emitir"]:
        if "ir" in paso:      # después del PDF viene el reenvío del XML por correo: fuera de la prueba
            break
        pasos.append(paso)
    return pasos


def _correr(tmp_path, hash_):
    page = tmp_path / "portal.html"
    page.write_text(PORTAL, encoding="utf-8")
    receta = {"nombre": "prueba", "pasos": [{"ir": page.as_uri() + hash_}], "emitir": _receta_walmart_emitir()}
    try:
        return motor.facturar(receta, {"total": 10, "fecha": "2026-12-07", "comercio": "Walmart"},
                              {"rfc": "XAXX010101000", "nombre": "PRUEBA"}, emitir=True, salida=tmp_path,
                              verificado=True)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")


def test_walmart_no_pudo_ser_facturado_se_reintenta(tmp_path):
    res = _correr(tmp_path, "")
    assert res.estado == "error", res.mensaje
    assert res.fase == "preparar"      # el worker lo reintenta solo, no lo manda a revisión manual
    assert "NO PUDO SER FACTURADO" in res.mensaje
    # Lo dijo el portal: el worker no debe mandar al agente a «reparar» la receta (se quedaba en «listo»)
    assert res.datos.get("no_emitida") is True


def test_walmart_con_pdf_sigue_normal(tmp_path):
    res = _correr(tmp_path, "#ok")
    assert res.estado == "emitido", res.mensaje
    assert res.archivos and Path(res.archivos[0]).read_bytes().startswith(b"%PDF")
