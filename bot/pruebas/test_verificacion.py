"""Candado antes de emitir y validación completa del CFDI."""
from decimal import Decimal
from facturador import motor
from backend import cfdi

PERFIL = {"rfc": "XAXX010101AB1", "nombre": "Juana Pérez López", "cp": "01430", "regimen": "612", "uso_cfdi": "G03"}


def test_pantalla_correcta():
    t = "RFC XAXX010101AB1\nJUANA PEREZ LOPEZ\nCódigo postal: 01430\nRégimen fiscal: 612 - Personas físicas\nUso CFDI: G03\nTotal $1,047.69"
    assert motor.revisar_confirmacion(t, PERFIL, {"total": 1047.69}) == ([], [])


def test_total_sin_propina_cuando_cuadra():
    # El Bajío 30/dic/2026: el portal muestra el subtotal (855.00); el ticket pagó 940.50 con propina 85.50
    t = "RFC XAXX010101AB1\nJUANA PEREZ LOPEZ\nTOTAL: $855.00"
    ok = {"total": 940.5, "subtotal": "855.00", "propina": "85.50"}
    assert "total" not in motor.revisar_confirmacion(t, PERFIL, ok)[1]
    # sin propina que lo explique, un total distinto sigue sin cuadrar
    assert "total" in motor.revisar_confirmacion(t, PERFIL, {"total": 940.5, "subtotal": "855.00"})[1]
    assert "total" in motor.revisar_confirmacion(t, PERFIL, {"total": 940.5, "subtotal": "855.00", "propina": "10"})[1]


def test_portal_con_otro_cp_regimen_y_uso():
    t = "RFC XAXX010101AB1 Juana Perez Lopez C.P. 06600 Régimen Fiscal 626 Uso de CFDI S01 Total 50.00"
    problemas, _ = motor.revisar_confirmacion(t, PERFIL, {"total": 50})
    assert len(problemas) == 3


def test_faltan_rfc_y_total():
    _, faltan = motor.revisar_confirmacion("Datos del cliente", PERFIL, {"total": 10})
    assert {"RFC", "total", "nombre"} <= set(faltan)


def _c(**kw):
    base = dict(uuid="U", version="4.0", serie=None, folio=None, fecha="", emisor_rfc="E", emisor_nombre=None,
                receptor_rfc="XAXX010101AB1", receptor_nombre="JUANA PEREZ LOPEZ", uso_cfdi="G03",
                subtotal=Decimal("10"), total=Decimal("10"), tipo="I", receptor_cp="01430", receptor_regimen="612")
    base.update(kw)
    return cfdi.CFDI(**base)


def test_cfdi_correcto_ignora_acentos():
    assert cfdi.validar(_c(), rfc_receptor="XAXX010101AB1", total_ticket=10, uso_cfdi="G03",
                        nombre="Juana Pérez López", cp="01430", regimen="612") == []


def test_cfdi_con_cp_nombre_y_regimen_distintos():
    p = cfdi.validar(_c(receptor_nombre="JUANA PEREZ", receptor_cp="01000", receptor_regimen="626"),
                     rfc_receptor="XAXX010101AB1", total_ticket=10, nombre="Juana Pérez López", cp="01430", regimen="612")
    assert len(p) == 3


def test_cp_de_la_tienda_no_bloquea_si_el_del_cliente_aparece():
    t = "Sucursal Centro C.P. 06600\nCliente XAXX010101AB1 Juana Perez Lopez Domicilio fiscal 01430 Régimen 612 Uso CFDI G03 Total 10.00"
    assert motor.revisar_confirmacion(t, PERFIL, {"total": 10})[0] == []


def test_rfc_en_dos_campos():
    t = "R.F.C.\nXAXX010101\nAB1\nJuana Perez Lopez\nTotal 10.00"
    assert "RFC" not in motor.revisar_confirmacion(t, PERFIL, {"total": 10})[1]
    assert "RFC" in motor.revisar_confirmacion("XAXX010101 otra cosa Total 10.00", PERFIL, {"total": 10})[1]


def test_rfc_capturado_al_inicio_cuenta():
    class P:
        def evaluate(self, *a):
            return "Detalle del ticket JUANA PEREZ LOPEZ Total $48.00 Uso CFDI G03"
    res = motor.Resultado(estado="error", receta="x")
    ctx = {"perfil": PERFIL, "ticket": {"total": 48}, "_verificado": False}
    import pytest
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), ctx, res)
    ctx["_rfc_capturado"] = True
    motor.verificar_antes_de_emitir(P(), ctx, res)   # ya no bloquea


def test_nombre_de_otra_persona_bloquea_en_portal_no_verificado():
    class P:
        def evaluate(self, *a):
            return "RFC XAXX010101AB1 Nombre: OTRA PERSONA DISTINTA C.P. 01430 Total 10.00"
    import pytest
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), {"perfil": PERFIL, "ticket": {"total": 10}}, motor.Resultado(estado="error", receta="x"))


def test_nombre_por_rfc_solo_con_marca_de_receta_y_rfc_capturado():
    """Deprisa (14/dic): el portal no muestra el nombre; solo se omite si la receta lo declara y el RFC se capturó."""
    class P:
        def evaluate(self, *a):
            return "Detalle de movimiento Total: $48.00"
    import pytest
    ctx = {"perfil": PERFIL, "ticket": {"total": 48}, "_rfc_capturado": True}
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))
    ctx["_nombre_por_rfc"] = True
    motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))
    del ctx["_rfc_capturado"]
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))


def test_total_por_ticket_solo_con_marca_y_folio_capturado():
    """Interfactura (19/dic): el formulario no muestra el total; se acepta solo si la receta lo declara y se capturó el folio."""
    class P:
        def evaluate(self, *a):
            return "Datos Fiscales RFC " + PERFIL["rfc"] + " " + PERFIL["nombre"]
    import pytest
    ctx = {"perfil": PERFIL, "ticket": {"total": 248}}
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))
    ctx["_total_por_ticket"] = True
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))
    ctx["_capturados"] = {"folio"}
    motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))


def test_cp_de_sucursal_y_aviso_no_bloquean():
    """Palacio de Hierro (12/dic): la pantalla final muestra el CP de la sucursal y el del aviso de privacidad."""
    from facturador.motor import revisar_confirmacion
    texto = ("Sucursal: 1008    Nombre: CENTRO SAP SANTA FE    Código Postal: 01509\n"
             "Seleccione los productos ... Total: 794.00\n"
             "El Palacio de Hierro, S.A. de C.V., con domicilio ubicado en: Durango No. 230 Col. Roma, "
             "Delegación Cuauhtémoc, Ciudad de México, C.P. 06700, realiza el tratamiento")
    problemas, _ = revisar_confirmacion(texto, {"rfc": "PEGJ800101AB1", "cp": "01430", "nombre": "X"}, {"total": 794})
    assert problemas == []


def test_cp_del_cliente_distinto_si_bloquea():
    from facturador.motor import revisar_confirmacion
    problemas, _ = revisar_confirmacion("Receptor: X  Código Postal: 01509  Total 10.00",
                                        {"rfc": "R", "cp": "01430"}, {"total": 10})
    assert problemas and "01509" in problemas[0]


def test_total_no_se_muestra_solo_con_marca_de_receta_y_rfc_capturado():
    """Interfactura (19/dic/2026): el formulario no muestra importes; solo se omite si la receta lo declara."""
    class P:
        def evaluate(self, *a):
            return "Datos Fiscales JUANA PEREZ LOPEZ Uso CFDI G03"
    import pytest
    ctx = {"perfil": PERFIL, "ticket": {"total": 248}, "_rfc_capturado": True}
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))
    ctx["_total_no_se_muestra"] = True
    motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))
    del ctx["_rfc_capturado"]
    with pytest.raises(motor.DatosNoCoinciden):
        motor.verificar_antes_de_emitir(P(), dict(ctx), motor.Resultado(estado="error", receta="x"))


def test_adjuntar_sin_archivo():
    import pytest
    from facturador import motor
    res = motor.Resultado(estado="", receta="x")
    with pytest.raises(motor.RecetaIncompleta):
        motor.ejecutar_paso(None, {"adjuntar": {"input[type=file]": "{ticket._foto}"}},
                            {"ticket": {"_foto": "/no/existe.jpg"}, "perfil": {}}, res, None)
