"""30/dic/2026: facturas que se quedaban solo con el PDF. El XML llegaba por correo y se tiraba («ya estaba guardada»),
o el portal daba otra cosa en vez del XML y no se volvía a pedir."""
import http.server
import threading
import uuid as U
from pathlib import Path

import yaml

from backend import correo
from facturador import motor

UUID = "A510280F-BC1E-4764-8586-70D6D4C812AB"
XML = (f'<?xml version="1.0" encoding="UTF-8"?><cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="BE" '
       'Folio="1" Fecha="2026-12-24T09:14:00" SubTotal="8.62" Total="10.00" TipoDeComprobante="I">'
       '<cfdi:Emisor Rfc="AAA010101AAA" Nombre="EMISOR"/><cfdi:Receptor Rfc="XAXX010101000" Nombre="P" UsoCFDI="G03"/>'
       '<cfdi:Complemento><tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" '
       f'UUID="{UUID}"/></cfdi:Complemento></cfdi:Comprobante>').encode()
RECETAS = Path(motor.__file__).parent / "recetas"


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, a=None):
        self.sql.append((q, a))
        return self


class Almacen:
    def __init__(self):
        self.rutas = []

    def subir(self, ruta, b, tipo):
        self.rutas.append((ruta, b))
        return ruta


def _fila(**k):
    return {"ticket_id": "t", "user_id": "u", "uuid_sat": U.UUID(UUID), "xml_path": None, **k}


def test_agrega_el_xml_que_llega_por_correo():
    c, a = Conn(), Almacen()
    assert correo.completar_factura(c, a, _fila(), [("f.pdf", b"%PDF"), ("f.xml", XML)])
    assert a.rutas == [(f"facturas/u/{UUID}.xml", XML)]
    assert any("xml_path = %s" in q for q, _ in c.sql) and any("- 'factura_enviada'" in q for q, _ in c.sql)
    assert not any("estado" in q for q, _ in c.sql)   # el ticket sigue en «Facturado»


def test_no_toca_si_ya_tiene_xml_o_es_de_otra_factura():
    for fila, archivos in ((_fila(xml_path="x.xml"), [("f.xml", XML)]), (_fila(), [("f.pdf", b"%PDF")]),
                           (_fila(uuid_sat=U.uuid4()), [("f.xml", XML)]), (_fila(), [("f.xml", b"<html>error</html>")])):
        c, a = Conn(), Almacen()
        assert not correo.completar_factura(c, a, fila, archivos)
        assert not c.sql and not a.rutas


def _portal(fallas: int):
    """Portal de prueba: /xml da una página de error las primeras `fallas` veces."""
    visto = {"n": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/xml":
                visto["n"] += 1
                cuerpo = b"<html>Ha ocurrido un error</html>" if visto["n"] <= fallas else XML
                extra = ("Content-Disposition", "attachment; filename=f.xml")
            else:
                cuerpo, extra = b"<html><body>Descarga Directa <a id=aXml href=/xml>XML</a></body></html>", ("X-A", "b")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header(*extra)
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *a):
            pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_port}/", visto


def _recuperar(tmp_path, monkeypatch, fallas):
    monkeypatch.setattr(motor._insistir_xml, "__defaults__", ((0.1, 0.1),))
    url, visto = _portal(fallas)
    receta = {"nombre": "x", "pasos": [{"ir": "no-se-usa"}], "emitir": [{"clic": "#jamas"}],
              "recuperar": [{"ir": url}, {"descargar": {"factura.xml": {"selector": "#aXml", "modo": "clic"}}}]}
    return motor.recuperar(receta, {}, {"rfc": "XAXX010101000", "nombre": "P"}, salida=tmp_path), visto


def test_vuelve_a_pedir_el_xml_y_no_emite(tmp_path, monkeypatch):
    res, visto = _recuperar(tmp_path, monkeypatch, 1)
    assert res.estado == "recuperado" and visto["n"] == 2
    assert Path(res.archivos[0]).read_bytes() == XML
    assert any("el portal no dio el XML" in b and "Ha ocurrido" in b for b in res.bitacora)


def test_si_nunca_da_el_xml_no_truena(tmp_path, monkeypatch):
    res, visto = _recuperar(tmp_path, monkeypatch, 9)
    assert res.estado == "recuperado" and visto["n"] == 3   # la factura ya existe: no se marca como falla


def test_recuperar_nunca_toca_el_boton_que_factura():
    con = 0
    for f in RECETAS.glob("*.yaml"):
        r = yaml.safe_load(f.read_text(encoding="utf-8"))
        if not r.get("recuperar"):
            continue
        con += 1
        clics = {str(p["clic"]) for p in r["recuperar"] if "clic" in p}
        assert not clics & {"#btn_generar_factura", "texto=Aceptar", "texto=Facturar"}, f.name
        assert clics.isdisjoint({str(p["clic"]) for p in r["emitir"][:1] if "clic" in p}), f.name
    assert con >= 2


def test_recupera_de_una_en_una():
    """30/dic/2026: los tres trabajadores entraron a la vez al mismo portal y contestó «Security violation»."""
    from contextlib import nullcontext
    from backend import worker

    class Ocupado(Conn):
        def transaction(self):
            return nullcontext()

        def fetchone(self):
            return {"si": False}
    c = Ocupado()
    assert worker.recuperar_xml(c, None, "w") is None
    assert len(c.sql) == 1 and "advisory" in c.sql[0][0]   # con el candado tomado no toca ningún ticket
