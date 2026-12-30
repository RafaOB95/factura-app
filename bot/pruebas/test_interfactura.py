"""Alsea/Interfactura (29/dic/2026): el ticket de Starbucks debe llegar a la receta interfactura y la receta
debe detectar la alerta «Información aún no disponible» del portal."""
from pathlib import Path

from facturador import ruteo
from facturador.motor import cargar_receta

AQUI = Path(__file__).resolve().parent.parent / "facturador"


def test_starbucks_rutea_a_interfactura_por_rfc_y_por_nombre():
    c = ruteo.cargar_comercios()
    assert ruteo.elegir({"rfc_emisor": "CSI020226MV4"}, c)[1]["receta"] == "interfactura"
    assert ruteo.elegir({"comercio": "Starbucks"}, c)[1]["receta"] == "interfactura"


def test_receta_interfactura_avisa_si_el_portal_no_tiene_aun_el_ticket():
    receta = cargar_receta(AQUI / "recetas" / "interfactura.yaml")
    pasos = [p for p in receta["pasos"] if "exigir_js" in p]
    assert pasos and "no disponible" in pasos[0]["exigir_js"]["mensaje"]
