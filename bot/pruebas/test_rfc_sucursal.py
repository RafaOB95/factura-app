"""Heladerías Santa Clara 14/dic: el número de sucursal "SUC.1000077CC..." se leía como RFC del emisor."""
from facturador.cruce import cruzar
import lector

TEXTO = """AV.HIDALG0 300
COL.SANTA CRUZ DE ARRIBA
RFC.G0E190925H21
SUC.1000077CCRAN PATI0 TEXOCO
0812/2026
"""


def test_sucursal_no_es_rfc():
    assert "SUC1000077CC" not in lector.buscar_rfcs(TEXTO)


def test_rfc_con_fecha_valida_se_sigue_leyendo():
    assert lector.buscar_rfcs("RFC: GJE190925H21\nSUC.1000077") == ["GJE190925H21"]
    assert lector.buscar_rfcs("R.F.C. NWM9709244W4") == ["NWM9709244W4"]


def test_cruce_toma_el_rfc_de_la_ia_si_el_ocr_no_halla_uno_valido():
    ocr = {"rfc_emisor": (lector.buscar_rfcs(TEXTO) or [None])[0], "faltan": []}
    datos, _ = cruzar(ocr, {"rfc_emisor": "GJE190925H21"})
    assert datos["rfc_emisor"] == "GJE190925H21"
