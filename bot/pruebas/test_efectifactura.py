"""EFECTIFACTURA (eGas): la hora de compra sale del texto del ticket y el comercio se rutea a su receta."""
import pytest

from facturador import motor
from facturador.ruteo import cargar_comercios, elegir

TEXTO = "Fecha deCompra:11/12/202613:06:02\nFecha deimpresion:11/12/202613:06:42\nTICKET:00000016092598"


def test_hora_compra_toma_la_de_compra_no_la_de_impresion():
    assert motor.resolver("{ticket.texto|hora_compra}", {"ticket": {"texto": TEXTO}}) == "13:06:02"


def test_hora_compra_con_hora_de_un_digito():
    assert motor._hora_compra("Fecha de compra: 01/12/2026 9:05:07") == "09:05:07"


def test_hora_compra_sin_hora_falla():
    with pytest.raises(motor.RecetaIncompleta):
        motor._hora_compra("sin hora")


def test_corceles_va_a_la_receta_efectifactura():
    clave, c = elegir({"rfc_emisor": "ESC120529P76", "comercio": "Estación de Servicio Corceles"}, cargar_comercios())
    assert c["receta"] == "efectifactura"
