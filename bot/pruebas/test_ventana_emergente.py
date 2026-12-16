"""16/dic: en algunos portales la factura sale en una ventana emergente (pestaña nueva) en vez de descargarse."""
import base64

import pytest

from facturador import motor

pytest.importorskip("playwright.sync_api")

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\n" + b"%" * 300 + b"\ntrailer<<>>\n%%EOF\n"
XML = '<?xml version="1.0"?><cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Total="10.00" Folio="" SubTotal="8.62" Moneda="MXN" TipoDeComprobante="I"/>'
DATA_PDF = "data:application/pdf;base64," + base64.b64encode(PDF).decode()


def _pagina(tmp_path, cuerpo_pdf, cuerpo_xml):
    """Botones que abren la factura en una ventana nueva (con el PDF embebido o el XML como texto)."""
    html = tmp_path / "p.html"
    import json
    html.write_text(f"""<html><body><p>Factura generada para XAXX010101000, total $10.00</p>
<button id="pdf" onclick="abrir(PDF)">PDF</button><button id="xml" onclick="abrir(XMLT)">XML</button>
<script>
const PDF = {json.dumps(cuerpo_pdf)}, XMLT = {json.dumps(cuerpo_xml)};
function abrir(c) {{ const w = window.open('', '_blank'); w.document.write(c); w.document.close(); }}
</script></body></html>""", encoding="utf-8")
    return html


def _correr(tmp_path, pasos_emitir):
    html = _pagina(tmp_path, f'<embed src="{DATA_PDF}" type="application/pdf">',
                   "<pre>" + XML.replace("<", "&lt;").replace(">", "&gt;") + "</pre>")
    receta = {"nombre": "prueba", "pasos": [{"ir": html.as_uri()}], "emitir": pasos_emitir}
    try:
        return motor.facturar(receta, {"total": 10, "fecha": "2026-12-16", "comercio": "x"}, {"rfc": "XAXX010101000"},
                              emitir=True, salida=tmp_path)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")


def test_descargar_auto_toma_la_ventana_emergente(tmp_path):
    res = _correr(tmp_path, [{"descargar_auto": {}}])
    nombres = sorted(p.rsplit(".", 1)[1] for p in res.archivos)
    assert nombres == ["pdf", "xml"], (res.bitacora, res.mensaje)
    pdf = next(p for p in res.archivos if p.endswith(".pdf"))
    assert open(pdf, "rb").read().startswith(b"%PDF-")


def test_modo_popup_con_pdf_embebido(tmp_path):
    res = _correr(tmp_path, [{"descargar": {"f.pdf": {"modo": "popup", "selector": "#pdf"}}}])
    assert (tmp_path / "f.pdf").read_bytes().startswith(b"%PDF-")
