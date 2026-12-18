import pytest

from facturador import motor

TEXTO = ("SET GG1 S.A DEC.V\nRFC:ST0970624BH8\nESTACIONAMIENTO PALMASUNO\nAV.EJERCITO NACIONAL,TORRE\n"
         "Fecha: 14/12/202619:35:56(-6)\nTicket:0097 001 1994307\n14/12/202619:05:43(-6)\nInicio:14/12/202619:05(-6)")


def test_nombre_del_estacionamiento_sin_espacios():
    assert motor.resolver("{ticket.texto|estacionamiento_nombre}", {"ticket": {"texto": TEXTO}}) == "PALMASUNO"


def test_hora_cobro_no_toma_la_de_entrada():
    assert motor.resolver("{ticket.texto|hora_cobro}", {"ticket": {"texto": TEXTO}}) == "19:35"


def test_sin_nombre_o_sin_hora_falla():
    with pytest.raises(motor.RecetaIncompleta):
        motor._estacionamiento_nombre("sin datos")
    with pytest.raises(motor.RecetaIncompleta):
        motor._hora_cobro("sin datos")
