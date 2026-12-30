"""30/dic/2026: lo que el doctor corregía en comercios.yaml no llegaba a los comercios que ya existían en la base, y
Starbucks (Alsea) entraba a la página de Domino's."""
from backend import sembrar_comercios, worker
from facturador import ruteo
from facturador.motor import Resultado, variables_del_ticket


class Conn:
    def __init__(self):
        self.args = {}
        self.rowcount = 1

    def execute(self, q, a=None):
        self.args[a["clave"]] = a
        assert "receta =" not in q and "modo =" not in q and "activo =" not in q
        return self


def test_sincroniza_rfc_alias_y_variables():
    c = Conn()
    assert sembrar_comercios.sincronizar(c) == len(c.args)
    assert "CSI020226MV4" in c.args["alsea"]["rfcs"] and "Starbucks" in c.args["alsea"]["variables"]


def test_cada_marca_de_alsea_abre_su_pagina():
    v = ruteo.cargar_comercios()["alsea"]["variables"]
    esperado = {"Starbucks": "Starbucks", "STARBUCKS COFFEE": "Starbucks", "Domino's Pizza": "Dominos", "Chili's": "Chilis",
                "P.F. Chang's": "PFC", "The Cheesecake Factory": "CCF", "It's Just Wings": "IJW", "Vips": "Vips",
                "Burger King": "BurgerKing", "Italianni's": "Italiannis", None: "Dominos"}
    for nombre, marca in esperado.items():
        r = variables_del_ticket(v, {"comercio": nombre})
        assert r["marca"] == marca and "por_nombre" not in r, nombre


def test_selector_que_falta_no_es_ticket_que_falta():
    """«no encontré '#persona' en la página» lo dice nuestra receta, no el portal: no se espera 36 h."""
    import datetime as dt
    t = {"id": "x", "fecha_compra": dt.date.today(), "datos": {"comercio": "Starbucks"}}
    r = Resultado(estado="incompleta", receta="interfactura", mensaje="no encontré '#persona' en la página")
    assert worker.reintento_por_falla_del_portal(None, t, "w", r, None) is None
