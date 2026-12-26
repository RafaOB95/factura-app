from backend.sembrar_comercios import duplicados


def test_mcdonalds_duplicado():
    comercios = [
        {"clave": "facturacionmcdonalds_com_mx", "receta": None, "dominio": "facturacionmcdonalds.com.mx", "activo": True},
        {"clave": "mcdonalds", "receta": "mcdonalds", "dominio": "facturacionmcdonalds.com.mx", "activo": True},
    ]
    assert duplicados(comercios) == [("facturacionmcdonalds_com_mx", "mcdonalds")]


def test_subdominio_y_sin_duplicado():
    comercios = [
        {"clave": "x", "receta": None, "dominio": "www.portal.com", "activo": True},
        {"clave": "y", "receta": "y", "dominio": "portal.com", "activo": True},
        {"clave": "z", "receta": None, "dominio": "otro.com", "activo": True},
        {"clave": "w", "receta": None, "dominio": "portal.com", "activo": False},
    ]
    assert duplicados(comercios) == [("x", "y")]


from backend.sembrar_comercios import limpiar_nombre, mismo_comercio, dudosos, es_compartido


def test_limpiar_nombre():
    assert limpiar_nombre("McDONALD'S, S.A. de C.V.") == "mcdonalds"
    assert limpiar_nombre("Mcdonalds") == "mcdonalds"
    assert limpiar_nombre("Cafetería Temín") == "cafeteria temin"
    assert limpiar_nombre("Tiendas Chedraui S A de C V") == "tiendas chedraui"


def test_plataforma_compartida_no_junta_por_dominio():
    a = {"clave": "resto_a", "receta": None, "dominio": "facturacion.parrot.rest", "activo": True}
    b = {"clave": "parrot", "receta": "parrot", "dominio": "facturacion.parrot.rest", "activo": True}
    assert es_compartido("facturacion.parrot.rest")
    assert not mismo_comercio(a, b)
    assert duplicados([a, b]) == []


def test_rfc_manda():
    a = {"clave": "x", "receta": None, "dominio": None, "rfcs": ["RAD161031RK1"], "activo": True}
    b = {"clave": "y", "receta": "y", "dominio": "otro.mx", "rfcs": ["RAD161031RK1"], "activo": True}
    c = {"clave": "z", "receta": "z", "dominio": "portal.mx", "rfcs": ["AAA010101AAA"], "activo": True}
    d = {"clave": "w", "receta": None, "dominio": "portal.mx", "rfcs": ["BBB010101BBB"], "activo": True}
    assert duplicados([a, b]) == [("x", "y")]
    assert duplicados([c, d]) == []   # mismo portal pero distinto RFC: franquicias distintas


def test_dudosos_mismo_nombre_otro_rfc():
    c = {"clave": "a", "nombre": "Toks", "rfcs": ["AAA010101AAA"], "activo": True}
    d = {"clave": "b", "nombre": "TOKS S.A. de C.V.", "rfcs": ["BBB010101BBB"], "activo": True}
    assert dudosos([c, d]) == [("a", "b")]


def test_contradice_por_rfc():
    from backend.worker import contradice
    c = {"rfcs": ["PPR110328A32"], "dominio": None}
    assert contradice(c, {"datos": {"rfc_emisor": "TTO211012HX9", "portal": "www.grupotelnet.com.mx/facturar"}})
    assert not contradice(c, {"datos": {"rfc_emisor": "PPR110328A32"}})
    assert not contradice({"rfcs": [], "dominio": None}, {"datos": {"rfc_emisor": "TTO211012HX9"}})
