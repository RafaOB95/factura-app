"""Ferrioni (portal Proscai, 24/dic/2026): el ticket estaba atado a Centro Santa Fe por un RFC mal leído y fallaba con
«El ticket [...] no fue encontrado»; el portal real es cw.pos.mx con «clave para facturar»."""
from pathlib import Path

from backend import worker
from facturador import motor, ruteo

RAIZ = Path(__file__).parent.parent / "facturador"


def test_nombre_en_tres_campos():
    assert motor.resolver("{n|nombre_pila}", {"n": "RAFAEL ORIHUELA GARCIA"}) == "RAFAEL"
    assert motor.resolver("{n|apellido1}", {"n": "RAFAEL ORIHUELA GARCIA"}) == "ORIHUELA"
    assert motor.resolver("{n|apellido2}", {"n": "RAFAEL ORIHUELA GARCIA"}) == "GARCIA"
    assert motor.resolver("{n|nombre_pila}", {"n": "JUAN MANUEL DE LA CRUZ PEREZ"}) == "JUAN MANUEL DE LA"
    assert motor._partes_nombre("ANA LOPEZ") == ("ANA", "LOPEZ", "")


def test_ferrioni_usa_receta_proscai():
    comercios = ruteo.cargar_comercios()
    clave, c = ruteo.elegir({"rfc_emisor": "CCA081015HLA", "comercio": "Ferrioni"}, comercios)
    assert clave == "ferrioni" and c["receta"] == "proscai"
    receta = motor.cargar_receta(RAIZ / "recetas" / "proscai.yaml")
    assert receta["pasos"][0] == {"ir": "{ticket.portal}"}


class _Conn:
    def __init__(self, filas):
        self.filas = filas

    def execute(self, sql, params=()):
        filas = self.filas
        return type("R", (), {"fetchall": lambda s: filas, "fetchone": lambda s: filas[0] if filas else None})()


def test_rfc_mal_leido_no_ata_al_comercio_equivocado():
    ferrioni = {"clave": "ferrioni", "dominio": "cw.pos.mx"}
    t = {"comercio_clave": "centro_santa_fe",
         "datos": {"portal": "https://cw.pos.mx/factura/ferrioni", "lectura_conflictos": ["rfc_emisor"]}}
    assert worker.rutear(_Conn([ferrioni]), t)["clave"] == "ferrioni"
    # Sin conflicto de RFC se respeta el comercio ya asignado
    t["datos"]["lectura_conflictos"] = []
    assert worker.rutear(_Conn([{"clave": "centro_santa_fe"}]), t)["clave"] == "centro_santa_fe"
