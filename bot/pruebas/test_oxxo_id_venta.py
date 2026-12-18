"""OXXO (18/dic): el OCR leyó el ID de venta «10MEX50DZ03» y el ticket decía «10MEX50DZO3» (la tienda
lleva letras). OXXO respondió «El campo ID de Venta es inválido». El motor prueba la lectura 0/O que sí
tiene la forma del ID; validar el ticket es de solo lectura (antes del punto de no retorno)."""
import re
from pathlib import Path
from unittest.mock import patch

import yaml

from facturador import motor

RECETA = yaml.safe_load((Path(__file__).parents[1] / "facturador/recetas/oxxo.yaml").read_text(encoding="utf-8"))
FORMATO = RECETA["formato_campos"]["id_venta"]
MSG = "OXXO no validó el ticket (folio, ID de venta, fecha o total no coinciden con el ticket)"


def test_mensaje_de_no_validar_no_se_confunde_con_ya_facturado():
    import re
    pasos = [p for p in RECETA["pasos"] if isinstance(p, dict) and "exigir_js" in p]
    msgs = [p["exigir_js"]["mensaje"] for p in pasos]
    assert MSG in msgs
    for m in msgs:
        assert not re.search(r"ya (fue|ha sido|se ha) factur", m, re.I)
    assert re.search(RECETA["rechazo_candidato"], MSG, re.I)


def _res(estado, mensaje="", fase="preparar"):
    return motor.Resultado(estado=estado, receta="oxxo", mensaje=mensaje, fase=fase)


def test_variante_del_id_con_letra_o():
    assert motor.variantes_formato("10MEX50DZ03", FORMATO)[0] == "10MEX50DZO3"


def test_id_bien_leido_no_genera_variantes():
    assert motor.variantes_formato("10MEX50JCT1", FORMATO) == []
    assert motor.variantes_formato("10MEX50DZO3", FORMATO) == []
    assert motor.variantes_formato(None, FORMATO) == []


def test_receta_prueba_el_id_corregido_y_lo_reporta():
    vistos = []
    ticket = {"folio": "1409339", "id_venta": "10MEX50DZ03", "total": 15,
              "candidatos": {"folio": ["1409339", "10MEX50DZ03"]}}

    def falso(receta, t, perfil, **kw):
        vistos.append((t["folio"], t["id_venta"]))
        return _res("simulado") if t["id_venta"] == "10MEX50DZO3" else _res("rechazado", MSG)

    with patch.object(motor, "facturar", falso):
        r = motor.facturar_probando(RECETA, ticket, {})
    assert r.estado == "simulado"
    assert r.datos["campos_usados"] == {"id_venta": "10MEX50DZO3"}
    assert "folio_usado" not in r.datos
    assert vistos == [("1409339", "10MEX50DZ03"), ("1409339", "10MEX50DZO3")]


def test_no_prueba_variantes_si_fallo_al_emitir():
    llamadas = []
    ticket = {"folio": "1409339", "id_venta": "10MEX50DZ03", "total": 15}
    with patch.object(motor, "facturar", lambda *a, **k: (llamadas.append(1), _res("rechazado", MSG, fase="emitir"))[1]):
        motor.facturar_probando(RECETA, ticket, {})
    assert len(llamadas) == 1


def test_mensaje_del_portal_tambien_activa():
    import re
    assert re.search(RECETA["rechazo_candidato"], "El campo ID de Venta es inválido, verifícalo", re.I)


# ---- 18/dic: «El campo ID de Venta es inválido» es rechazo del portal (el ticket), no falla de la receta.
# Antes caía en exigir_js (PortalError): entraba el agente, fallaba igual y el ticket se iba a «manual»
# sin releer la foto.
def _paso_error():
    pasos = RECETA["pasos"]
    i_validar = next(i for i, p in enumerate(pasos) if p.get("clic") == "[id='form:validarTicket']")
    i_exigir = next(i for i, p in enumerate(pasos) if "exigir_js" in p)
    i_error = next(i for i, p in enumerate(pasos) if "error_si_texto" in p)
    assert i_validar < i_error < i_exigir
    return pasos[i_error]


def test_id_invalido_es_rechazo_del_portal(tmp_path):
    import pytest
    from playwright.sync_api import sync_playwright
    paso = _paso_error()
    res = motor.Resultado(estado="", receta="oxxo")
    with sync_playwright() as p:
        nav = p.chromium.launch()
        page = nav.new_page()
        page.set_content("<p>Ticket pendiente por validar</p><p>🤖¿Necesitas asistencia? GINA puede ayudarte.</p>"
                         "<div>El campo ID de Venta es inválido, verifícalo en tu ticket de compra.</div>")
        with pytest.raises(motor.PortalRechazo) as e:
            motor.ejecutar_paso(page, paso, {}, res, tmp_path)
        # Página sin el error (ticket validado): el paso no estorba
        page.set_content("<table id='form:tblTickets'><tr><td><img src='valida.png'></td></tr></table>")
        motor.ejecutar_paso(page, paso, {}, res, tmp_path)
        nav.close()
    msg = str(e.value)
    assert msg.startswith("El campo ID de Venta es inválido")
    # El motor sigue probando la otra lectura con este mensaje, y el worker lo releerá de la foto
    import re
    from backend.worker import NO_EXISTE
    assert re.search(RECETA["rechazo_candidato"], msg, re.I)
    assert NO_EXISTE.search(msg)


def test_parecidos_cuando_ya_tiene_forma():
    alts = motor.parecidos_formato("10MEX50DZO3", FORMATO)
    assert alts and all(re.fullmatch(FORMATO, a) for a in alts)
    assert "10MEX50DZQ3" in alts or "10MEX50DZD3" in alts
    assert motor.parecidos_formato("10MEX50DZ03", FORMATO) == []   # no cumple forma: eso lo cubre variantes_formato


def test_candidatos_del_doctor_se_prueban_primero(monkeypatch):
    usados = []

    def falso(receta, ticket, perfil, **kw):
        usados.append(ticket["id_venta"])
        if ticket["id_venta"] == "10MEX50DZQ3":
            return motor.Resultado(estado="simulado", receta="oxxo")
        return motor.Resultado(estado="rechazado", receta="oxxo", mensaje="El campo ID de Venta es inválido")
    monkeypatch.setattr(motor, "facturar", falso)
    receta = {"rechazo_candidato": "ID de Venta es inv", "formato_campos": {"id_venta": FORMATO}}
    t = {"id_venta": "10MEX50DZO3", "candidatos": {"id_venta": ["10MEX50DZD3", "10MEX50DZQ3"]}}
    r = motor.facturar_probando(receta, t, {})
    assert r.estado == "simulado" and usados[:3] == ["10MEX50DZO3", "10MEX50DZD3", "10MEX50DZQ3"]
    assert r.datos["campos_usados"] == {"id_venta": "10MEX50DZQ3"}


def test_cero_puede_ser_d():
    assert "10MEX50DZD3" in motor.variantes_formato("10MEX50DZ03", FORMATO, maximo=5)
