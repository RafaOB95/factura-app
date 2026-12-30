"""30/dic/2026 (El Bajío): pagó 940.50 con 85.50 de propina; la factura correcta es de 855.00. El bot la emitió bien, pero al
guardarla la iba a marcar «no cuadra», y si llegaba por correo no la habría ligado al ticket."""
from decimal import Decimal
from types import SimpleNamespace

from backend import cfdi, correo, worker

BAJIO = {"subtotal": "855.00", "propina": "85.50", "total": 940.5}


def _factura(total):
    return SimpleNamespace(receptor_nombre=None, receptor_cp=None, receptor_regimen=None, uso_cfdi="G03", tipo="I",
                           receptor_rfc="XAXX010101000", emisor_rfc="AAA010101AAA", total=Decimal(total))


def _problemas(factura, datos):
    t = {"total": Decimal(str(datos["total"])), "datos": datos}
    return cfdi.validar(_factura(factura), rfc_receptor="XAXX010101000", total_ticket=float(t["total"]),
                        otros_totales=worker.totales_facturables(t))


def test_se_acepta_sin_propina_solo_si_las_cuentas_cuadran():
    assert _problemas("855.00", BAJIO) == [] and _problemas("940.50", BAJIO) == []
    assert _problemas("800.00", BAJIO)                                          # otro importe: sigue sin cuadrar
    assert _problemas("855.00", {**BAJIO, "propina": "50.00"})                  # subtotal + propina no da el total
    assert _problemas("855.00", {"subtotal": "855.00", "total": 940.5})         # no hay propina en el ticket
    assert _problemas("468.00", {"total": 484.0, "total_facturable": "468.00"}) == []


def test_por_correo_se_liga_al_ticket():
    f = {"receptor": "XAXX010101000", "xml": True, "total": 855.0, "emisor": "AAA010101AAA"}
    tickets = [{"id": 1, **BAJIO}, {"id": 2, "total": 99.0}]
    assert correo.elegir_ticket(f, tickets, "XAXX010101000")["id"] == 1
    # con dos posibles no se adivina
    assert correo.elegir_ticket({**f, "emisor": None}, [*tickets, {"id": 3, "total": 855.0}], "XAXX010101000") is None
