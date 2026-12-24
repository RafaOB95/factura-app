"""Farmacia San Pablo (24/dic): el ticket de 570.00 incluye 20.00 de propina y dice «Monto a facturar: $550.00».
El portal solo reconoce 550.00. El motor usa ese monto como total desde el primer intento."""
from facturador import motor


def _probar(ticket):
    vistos = []

    def falso(receta, t, perfil, **kw):
        vistos.append(t["total"])
        return motor.Resultado(estado="simulado", receta="pegaso")

    orig = motor.facturar
    motor.facturar = falso
    try:
        r = motor.facturar_probando({}, ticket, {})
    finally:
        motor.facturar = orig
    return r, vistos


def test_usa_monto_sin_propina():
    r, vistos = _probar({"folio": "2098858352", "total": 570.0, "monto_a_facturar": "S550.00"})
    assert vistos == [550.0]
    assert r.datos["total_usado"] == "550.00"


def test_sin_monto_no_cambia_nada():
    r, vistos = _probar({"folio": "1", "total": 570.0})
    assert vistos == [570.0] and "total_usado" not in r.datos


def test_monto_mayor_al_total_se_ignora():
    _, vistos = _probar({"folio": "1", "total": 100.0, "monto_a_facturar": "550.00"})
    assert vistos == [100.0]
