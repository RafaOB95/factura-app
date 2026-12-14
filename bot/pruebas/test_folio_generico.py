"""Deprisa (14/dic): el lector genérico tomaba «APARC» de «Ticket Aparc.Limitado» como folio.
Un folio necesita al menos un dígito."""
from lector import campos_genericos, leer_texto

TEXTO = """PARA FACTURAR INGRESA A:
www.deprisa.com.mx
DEPRISA PLAZA JUAREZ
RFC MX: DEP9310017T6
CA14 07/12/26 16:43
Recibo 52237
Ticket Aparc.Limitado
PJuar No.025035
Total bruto 60.00""".upper()


def test_palabra_sin_digitos_no_es_folio():
    assert campos_genericos(TEXTO, TEXTO.split("\n")).get("folio") in (None, "")


def test_deprisa_no_lee_aparc():
    d = leer_texto(TEXTO.split("\n"))
    assert d.get("folio") != "APARC"


def test_folio_alfanumerico_sigue():
    assert campos_genericos("FOLIO: AB-12345", []) == {"folio": "AB-12345"}
    assert campos_genericos("TICKET # 0012345", []) == {"folio": "0012345"}


def test_deprisa_folio_es_el_boleto_y_la_receta_lo_usa():
    import yaml
    from pathlib import Path
    from facturador.motor import resolver
    d = leer_texto(TEXTO.split("\n"))
    assert d["comercio_clave"] == "deprisa"
    assert d["folio"] == "025035" and d["recibo"] == "52237"
    assert "folio" not in d["faltan"]
    receta = yaml.safe_load((Path(__file__).parents[1] / "facturador/recetas/deprisa.yaml").read_text())
    campos = next(p["llenar"] for p in receta["pasos"] if "llenar" in p)
    ctx = {"ticket": {**d, "texto": TEXTO}, "perfil": {"correo": "x@y.z"}}
    assert resolver(campos["#txtNumeroBoletoCliente"], ctx) == "25035"
    assert resolver(campos["#txtReciboCliente"], ctx) == "52237"
