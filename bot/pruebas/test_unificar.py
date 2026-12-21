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
