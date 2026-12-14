"""Walmart 13/dic: al emitir, el portal dijo «EL TICKET NO PUDO SER FACTURADO, POR FAVOR INTÉNTALO NUEVAMENTE».
No se generó factura, así que se reintenta solo más tarde en vez de quedarse en revisión."""
from types import SimpleNamespace as R

from backend.worker import portal_pide_reintentar

MSG = "EL TICKET NO PUDO SER FACTURADO, POR FAVOR INTÉNTALO NUEVAMENTE"


def test_walmart_no_pudo_facturar_se_reintenta():
    assert portal_pide_reintentar(R(estado="rechazado", fase="emitir", mensaje=MSG))


def test_otros_rechazos_al_emitir_no():
    assert not portal_pide_reintentar(R(estado="rechazado", fase="emitir", mensaje="Datos no encontrados"))
    assert not portal_pide_reintentar(R(estado="incompleta", fase="emitir", mensaje="no encontré '#invoice_pdf_iframe'"))


def test_antes_de_emitir_sigue_el_camino_normal():
    assert not portal_pide_reintentar(R(estado="rechazado", fase="llenar", mensaje=MSG))
