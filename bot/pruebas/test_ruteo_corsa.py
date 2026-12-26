from facturador.ruteo import cargar_comercios, elegir


def test_corsa_en_sams_va_a_su_receta():
    # Estacionamiento Corsa dentro de Sam's Santa Fe: no debe caer en Walmart (25/dic/2026)
    com = cargar_comercios()
    for t in ({"rfc_emisor": "ECO910617F76", "comercio": "Estacionamientos Corsa (Sams Santa Fe)"},
              {"comercio": "Estacionamientos Corsa (Sam's Santa Fe)"}):
        clave, c = elegir(t, com)
        assert clave == "corsa" and c["receta"] == "corsa"
