from backend.constancia import completar, leer

TEXTO = """Datos del domicilio registrado
Código Postal:01430 Tipo de Vialidad: CALLE
Nombre de Vialidad: PRIVADA DE LOS PINOS Número Exterior: 12
Número Interior: 3 Nombre de la Colonia: COLINAS DEL SUR
Nombre de la Localidad: CIUDAD DE MEXICO Nombre del Municipio o Demarcación Territorial: ALVARO OBREGON
Nombre de la Entidad Federativa: CIUDAD DE MEXICO Entre Calle:
RFC: PEGJ800101AB1
"""


def test_lee_domicilio():
    d = leer(TEXTO)
    assert d["cp"] == "01430"
    assert d["calle"] == "PRIVADA DE LOS PINOS"
    assert d["num_ext"] == "12" and d["num_int"] == "3"
    assert d["colonia"] == "COLINAS DEL SUR"
    assert d["municipio"] == "ALVARO OBREGON"
    assert d["estado"] == "CIUDAD DE MEXICO"
    assert d["rfc"] == "PEGJ800101AB1"
    assert "entre_calle" not in d


def test_no_pisa_lo_escrito():
    assert completar({"calle": "MI CALLE"}, {"calle": "OTRA", "colonia": "X"}) == {"calle": "MI CALLE", "colonia": "X"}
