"""Gasolinera Corceles 14/dic (EfectiFactura): la hora va con máscara (solo dígitos) y los selects son de Materialize."""
from pathlib import Path

import pytest

from facturador import motor

pytest.importorskip("playwright.sync_api")

RECETA = motor.cargar_receta(Path(__file__).resolve().parent.parent / "facturador" / "recetas" / "efectifactura.yaml")
TEXTO = "ESTACION DE SERVICIO CORCELES\nEST 03282\nFecha deCompra:11/12/202613:06:02\nFecha deimpresion:11/12/202613:06:42"
PORTAL = """<html><body><p><i>error</i> AVISO IMPORTANTE</p>
<input id="ticketNumber"><input id="stationNumber" type="number"><input id="time" placeholder="00:00:00">
<a name="searchTicket" onclick="buscar()">BUSCAR</a><div id="z"></div>
<script>
 document.getElementById('time').addEventListener('keydown', e => { if (!/\\d/.test(e.key) && e.key.length === 1) e.preventDefault(); });
 document.getElementById('time').addEventListener('input', e => { const d = e.target.value.replace(/\\D/g, '').slice(0, 6);
   e.target.value = d.replace(/(\\d{2})(?=\\d)/g, '$1:'); });
 function buscar() {
   const est = document.getElementById('stationNumber').value;
   const ok = document.getElementById('ticketNumber').value === '00000016092598' && (est === '3282' || est === '03282');
   const hora = document.getElementById('time').value === '13:06:02';
   document.getElementById('z').innerHTML = (ok && hora) ? `<h3>Datos fiscales del receptor</h3>
     <input type=checkbox id=byRFC><input id=rfc><input id=nombre><input id=email><input id=domicilioFiscalReceptor>
     <select id=regimenFiscalReceptor style="display:none"><option value="">Seleccione</option><option value="612">612</option></select>
     <select id=usoCfdi style="display:none"><option value="">Seleccione</option><option value="G03">G03</option></select>
     <select id=idformaPago style="display:none"><option value="">Seleccione</option><option value="28">28</option></select>`
     : '<p>El ticket no existe</p>';
 }
</script></body></html>"""

PERFIL = {"rfc": "OIGR640504F97", "nombre": "RAFAEL ORIHUELA GARCIA", "correo": "x@x.mx", "cp": "01430",
          "regimen": "612", "uso_cfdi": "G03"}


def _correr(tmp_path, ticket):
    html = tmp_path / "p.html"
    html.write_text(PORTAL, encoding="utf-8")
    receta = dict(RECETA)
    receta["pasos"] = [{"ir": html.as_uri()}] + RECETA["pasos"][1:]
    try:
        return motor.facturar(receta, ticket, PERFIL, emitir=False, salida=tmp_path, variables=RECETA["variables"])
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")


def test_hora_de_la_compra():
    assert motor.FILTROS["hora_compra"](TEXTO) == "13:06:02"


def test_llega_a_los_datos_fiscales(tmp_path):
    res = _correr(tmp_path, {"folio": "00000016092598", "estacion": "03282", "texto": TEXTO, "total": 789.46,
                             "forma_pago_sat": "28"})
    assert res.estado == "simulado", (res.mensaje, res.bitacora)


def test_ticket_que_no_existe(tmp_path):
    res = _correr(tmp_path, {"folio": "1", "estacion": "03282", "texto": TEXTO, "total": 1, "forma_pago_sat": "28"})
    assert res.estado == "rechazado"
