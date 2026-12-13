"""Pruebas del cruce de lecturas y de los candidatos. Correr desde bot/:  python -m pytest pruebas -q"""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from facturador import cruce, motor  # noqa: E402

# Ticket real de San Pablo (sucursal Pharma Plus, 08/12/2026): el portal solo acepta el No. de Entrega
IA_SAN_PABLO = {
    "comercio": "San Pablo", "rfc_emisor": "PPL961114GZ1", "fecha": "2026-12-08", "total": 321.0,
    "numeros": [
        {"etiqueta": "No. de Pedido", "valor": "1542424075"},
        {"etiqueta": "No. de Entrega", "valor": "2098397931"},
        {"etiqueta": "No. de Orden", "valor": "0003492464202612086853692"},
        {"etiqueta": "Servicio a domicilio Tel.", "valor": "53549000"},
        {"etiqueta": "Membresía Club Salud", "valor": "0103432403"},
        {"etiqueta": "Código de barras", "valor": "7501017367337"},
    ],
}
OCR_SAN_PABLO = {"comercio_clave": "san_pablo", "rfc_emisor": "PPL961114GZ1", "fecha": "2026-12-08",
                 "total": 321.0, "folio": "2098397931", "faltan": []}


def test_coinciden_sin_conflictos():
    datos, conflictos = cruce.cruzar(OCR_SAN_PABLO, IA_SAN_PABLO)
    assert conflictos == []
    assert datos["total"] == 321.0 and datos["folio"] == "2098397931"


def test_candidatos_no_incluyen_telefono_membresia_ni_barras():
    c = cruce.candidatos_folio(OCR_SAN_PABLO, IA_SAN_PABLO)
    assert c[0] == "2098397931"                      # la regla del comercio va primero
    assert "1542424075" in c and "0003492464202612086853692" in c
    assert not {"53549000", "0103432403", "7501017367337"} & set(c)


def test_sin_regla_de_comercio_manda_la_etiqueta_de_facturacion():
    ia = {"numeros": [{"etiqueta": "No. de Orden", "valor": "0003492464202612086853692"},
                      {"etiqueta": "Folio para facturación", "valor": "2098397931"},
                      {"etiqueta": "No. de Pedido", "valor": "1542424075"}]}
    assert cruce.candidatos_folio({}, ia)[0] == "2098397931"


def test_conflicto_en_total_guarda_ambos_valores():
    ocr = {**OCR_SAN_PABLO, "total": 32.0}
    datos, conflictos = cruce.cruzar(ocr, IA_SAN_PABLO)
    assert conflictos == ["total"]
    assert datos["total"] == 321.0                    # manda la IA, que ve el ticket entero
    assert datos["candidatos"]["total"] == [321.0, 32.0]


def test_lo_que_solo_leyo_la_ia_completa_y_quita_de_faltan():
    ocr = {"comercio_clave": "san_pablo", "faltan": ["fecha", "total", "folio"]}
    datos, _ = cruce.cruzar(ocr, IA_SAN_PABLO)
    assert datos["fecha"] == "2026-12-08" and datos["total"] == 321.0 and datos["folio"] == "2098397931"
    assert datos["faltan"] == []


# ---- facturar_probando: el portal valida cuál candidato es el bueno
def _res(estado, mensaje="", fase="preparar"):
    return motor.Resultado(estado=estado, receta="pegaso", mensaje=mensaje, fase=fase)


RECETA = {"nombre": "pegaso", "rechazo_candidato": "Datos no encontrados", "pasos": []}
TICKET = {"folio": "0003492464202612086853692", "total": 321.0,
          "candidatos": {"folio": ["0003492464202612086853692", "2098397931", "1542424075"]}}


def test_prueba_el_siguiente_candidato_hasta_que_el_portal_lo_reconoce():
    vistos = []

    def falso(receta, ticket, perfil, **kw):
        vistos.append(ticket["folio"])
        return _res("simulado") if ticket["folio"] == "2098397931" else _res("rechazado", "Datos no encontrados con parámetros: x")

    with patch.object(motor, "facturar", falso):
        r = motor.facturar_probando(RECETA, TICKET, {})
    assert r.estado == "simulado" and r.datos["folio_usado"] == "2098397931"
    assert vistos == ["0003492464202612086853692", "2098397931"]


def test_no_reintenta_si_la_receta_no_lo_pide_o_el_error_es_otro():
    llamadas = []

    def falso(receta, ticket, perfil, **kw):
        llamadas.append(1)
        return _res("rechazado", "Datos no encontrados")

    with patch.object(motor, "facturar", falso):
        motor.facturar_probando({"nombre": "x", "pasos": []}, TICKET, {})
    assert len(llamadas) == 1

    llamadas.clear()
    with patch.object(motor, "facturar", lambda *a, **k: (llamadas.append(1), _res("error", "tardó demasiado"))[1]):
        motor.facturar_probando(RECETA, TICKET, {})
    assert len(llamadas) == 1


def test_no_reintenta_despues_del_punto_de_no_retorno():
    llamadas = []
    with patch.object(motor, "facturar", lambda *a, **k: (llamadas.append(1), _res("rechazado", "Datos no encontrados", fase="emitir"))[1]):
        motor.facturar_probando(RECETA, TICKET, {})
    assert len(llamadas) == 1


def test_respeta_el_maximo_de_intentos():
    llamadas = []
    ticket = {"folio": "11111", "total": 5, "candidatos": {"folio": [f"{i}2345" for i in range(1, 9)]}}
    with patch.object(motor, "facturar", lambda *a, **k: (llamadas.append(1), _res("rechazado", "Datos no encontrados"))[1]):
        r = motor.facturar_probando(RECETA, ticket, {}, max_intentos=3)
    assert len(llamadas) == 3 and r.estado == "rechazado"


# ---- selección en combos del portal (régimen y uso de CFDI)
def test_elige_regimen_por_codigo_o_por_nombre():
    por_codigo = [["", "Seleccione"], ["601", "601 - General de Ley Personas Morales"], ["612", "612 - Personas Físicas"]]
    por_nombre = [["1", "Seleccione"], ["7", "Personas Físicas con Actividades Empresariales y Profesionales"]]
    suelto = [["a", "Régimen 612 (PF)"], ["b", "Régimen 601"]]
    assert motor.elegir_opcion(por_codigo, "612") == "612"
    assert motor.elegir_opcion(por_nombre, "612") == "7"
    assert motor.elegir_opcion(suelto, "612") == "a"
    assert motor.elegir_opcion([["", "Seleccione"]], "612") is None
    assert motor.elegir_opcion([["601", "601 - General"]], "612") is None


def test_elige_uso_cfdi_por_codigo_o_por_nombre():
    assert motor.elegir_opcion([["G03", "G03 - Gastos en general"]], "G03") == "G03"
    assert motor.elegir_opcion([["3", "Gastos en general"], ["1", "Adquisición de mercancías"]], "G03") == "3"


# --- portales lentos -------------------------------------------------------------------------

def test_url_lenta_no_se_descarta():
    """Un portal que solo tarda lanza PortalLento (se reintenta); uno que no existe devuelve False."""
    from playwright.sync_api import TimeoutError as PWTimeout
    from facturador import agente

    class Lenta:
        def goto(self, *a, **k):
            raise PWTimeout("Timeout 60000ms exceeded")

    class Rota:
        def goto(self, *a, **k):
            raise Exception("net::ERR_NAME_NOT_RESOLVED")

    import pytest
    with pytest.raises(agente.PortalLento):
        agente.url_responde(Lenta(), "https://lento.example.com", espera=1)
    assert agente.url_responde(Rota(), "https://no-existe.example.com", espera=1) is False


def test_codigo_js_con_llaves_no_es_un_dato():
    from facturador import motor
    assert motor.resolver("(() => { const b = 1; return b })()", {}) == "(() => { const b = 1; return b })()"
    assert motor.resolver("{ticket.total|monto2}", {"ticket": {"total": 3}}) == "3.00"


def test_numero_de_orden_no_es_rfc():
    import lector
    assert lector.buscar_rfcs("#orden 111226-P-0004".upper()) == []
    assert lector.buscar_rfcs("RFC OIGR640504F97") == ["OIGR640504F97"]
    assert lector.buscar_rfcs("R.F.C.: PPL-961114-GZ1") == ["PPL961114GZ1"]


def test_filtro_ruta_para_parrot():
    from facturador import motor
    assert motor.resolver("{u|ruta}", {"u": "https://facturacion.parrot.rest/yummy-bear-cdmx/"}) == "yummy-bear-cdmx"


def test_costo_ia_por_modelo():
    from facturador import uso_ia
    assert uso_ia.costo("claude-sonnet-5-5", 1_000_000, 0) == 2.0
    assert uso_ia.costo("haiku", 0, 1_000_000) == 0.5
    assert uso_ia.costo("opus", 0, 0, 1_000_000) == 0.2
    uso_ia.tomar()
    uso_ia.de_claude_code("lectura", "sonnet", {"usage": {"input_tokens": 10, "cache_creation_input_tokens": 5,
                                                          "output_tokens": 3, "cache_read_input_tokens": 100},
                                                "total_cost_usd": 0.0123})
    fila = uso_ia.tomar()[0]
    assert (fila["entrada"], fila["salida"], fila["cache"], fila["costo"]) == (15, 3, 100, 0.0123)


def test_apilar_partes_de_ticket_largo():
    """Ticket largo en partes: el OCR las recibe una debajo de otra, al mismo ancho."""
    import io
    from PIL import Image
    import lector
    def jpg(w, h, color):
        b = io.BytesIO(); Image.new("RGB", (w, h), color).save(b, "JPEG"); return b.getvalue()
    junta = Image.open(io.BytesIO(lector.apilar([jpg(600, 1500, "white"), jpg(660, 1400, "gray")])))
    assert junta.width == 660 and junta.height > 2800
    assert lector.apilar([b"x"]) == b"x"


def test_codigo_de_barras_manda_sobre_el_ocr(tmp_path):
    """Palacio de Hierro: el OCR perdió el 1 inicial del código de 18 dígitos; el código de barras es exacto."""
    import pytest
    zxingcpp = pytest.importorskip("zxingcpp")
    from PIL import Image
    import lector
    codigo = "100847503431112262"
    import numpy as np
    img = Image.fromarray(np.array(zxingcpp.write_barcode_to_image(
        zxingcpp.create_barcode(codigo, zxingcpp.BarcodeFormat.ITF), scale=3)))
    lienzo = Image.new("L", (img.width + 200, img.height + 400), 255)
    lienzo.paste(img, (100, 200))
    ruta = tmp_path / "barras.png"
    lienzo.save(ruta)
    assert lector.codigos_de_barras(str(ruta)) == [codigo]
    d = lector.corregir_con_barras({"codigo_facturacion": "00847503431112262"}, [codigo])
    assert d["codigo_facturacion"] == codigo and d["corregido_por_barras"]["codigo_facturacion"] == "00847503431112262"
    # Un número distinto (no es error de lectura) no se toca
    assert lector.corregir_con_barras({"folio": "12345678"}, [codigo])["folio"] == "12345678"


def test_cinemex_complejo_aunque_el_ocr_lea_couplejo():
    """Cinemex Santa Fe (12/dic): el OCR leyó «Couplejo: SFE» y el portal pidió el complejo al usuario."""
    import lector
    renglones = ["OPERADORA DE CINENAS SA DE CV.", "RFC 0C1970818KX9", "1SAL GDE 105.00", "Anount Due $105.00",
                 "Ticket:1281666 12/12/2026 20:10:49", "Couplejo: SFE Opr:662165 AXEL BRAYAN", "www.cinemex.com"]
    d = lector.leer_texto(renglones)
    assert d["comercio_clave"] == "cinemex"
    assert d["folio"] == "1281666" and d["sucursal_codigo"] == "SFE"
    assert "sucursal_codigo" not in d.get("faltan", [])
