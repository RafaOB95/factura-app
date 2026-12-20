"""Parco (19/dic): el portal pide los últimos 8 caracteres del boleto UUID, sin guiones."""
from facturador.motor import FILTROS


def test_ultimos8_de_uuid():
    assert FILTROS["ultimos8"]("8cb4fd47-9800-47b4-8346-ff3600b47e1d") == "00b47e1d"
