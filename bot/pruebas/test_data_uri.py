import base64

from facturador.motor import _cuerpo_data_uri


def test_data_uri_base64():
    cuerpo = b"%PDF-1.4 hola"
    href = "data:application/pdf;base64," + base64.b64encode(cuerpo).decode()
    assert _cuerpo_data_uri(href) == cuerpo


def test_data_uri_xml_con_bom():
    cuerpo = b"\xef\xbb\xbf<?xml version='1.0'?><cfdi:Comprobante/>"
    href = "data:text/xml;base64," + base64.b64encode(cuerpo).decode()
    assert _cuerpo_data_uri(href) == cuerpo


def test_no_es_data_uri():
    assert _cuerpo_data_uri("/Visor/abc") is None
    assert _cuerpo_data_uri("") is None
