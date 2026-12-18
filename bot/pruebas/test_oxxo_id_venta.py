"""OXXO (18/dic): el OCR leyó el ID de venta «10MEX50DZ03» y el ticket decía «10MEX50DZO3» (la tienda
lleva letras). OXXO respondió «El campo ID de Venta es inválido». El motor prueba la lectura 0/O que sí
tiene la forma del ID; validar el ticket es de solo lectura (antes del punto de no retorno)."""
from pathlib import Path
from unittest.mock import patch

import yaml

from facturador import motor

RECETA = yaml.safe_load((Path(__file__).parents[1] / "facturador/recetas/oxxo.yaml").read_text(encoding="utf-8"))
FORMATO = RECETA["formato_campos"]["id_venta"]
MSG = next(p["exigir_js"]["mensaje"] for p in RECETA["pasos"] if "exigir_js" in p)


def _res(estado, mensaje="", fase="preparar"):
    return motor.Resultado(estado=estado, receta="oxxo", mensaje=mensaje, fase=fase)


def test_variante_del_id_con_letra_o():
    assert motor.variantes_formato("10MEX50DZ03", FORMATO) == ["10MEX50DZO3"]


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


def test_rechazo_generico_no_se_toma_como_ya_facturado():
    """18/dic: el texto fijo de la receta decía «o ya fue facturado» y el worker lo tomó como ticket ya
    facturado (avisó «estamos recuperando tu XML y PDF» sin haber factura)."""
    import inspect
    import re
    from backend import worker
    fuente = inspect.getsource(worker)
    patron = re.search(r're\.search\(r"(ya \(fue[^"]+)"', fuente).group(1)
    assert not re.search(patron, MSG, re.I)
    assert re.search(patron, "Este ticket ya fue facturado", re.I)
