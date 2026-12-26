from backend.worker import respuesta_por_etiqueta


def test_num_ticket_se_contesta_con_el_folio():
    r = respuesta_por_etiqueta([{"sel": "#txtNumTicket", "etiqueta": "Num. Ticket"}], {"folio": "2612172249098780317"})
    assert r == {"#txtNumTicket": "2612172249098780317"}


def test_lista_sin_dato_conocido_queda_para_la_ia():
    assert respuesta_por_etiqueta([{"sel": "#selectunidad", "etiqueta": "selectunidad"}], {"folio": "1"}) == {}


def test_falla_pasajera():
    from backend.worker import FALLA_PASAJERA
    assert FALLA_PASAJERA.search("Ha ocurrido un error mientras se procesaba la solicitud")
    assert FALLA_PASAJERA.search("ITU NO DISPONIBLE, INTENTE EN MEDIA HORA")
    # Office Depot (2026-12-18): el ITU queda reservado un rato tras validar
    assert FALLA_PASAJERA.search("Este ticket está siendo utilizado en este momento. Intentar de nuevo en media hora")
    assert FALLA_PASAJERA.search("tiempo de espera agotado")
    assert not FALLA_PASAJERA.search("El ticket [123] no fue encontrado")


def test_office_depot_media_hora():
    from backend.worker import FALLA_PASAJERA
    assert FALLA_PASAJERA.search("este ticket está siendo utilizado en este momento y pide intentar de nuevo en media hora")


def test_ticket_reciente_se_reintenta(monkeypatch):
    import datetime as dt
    from backend import worker
    llamadas = {}

    class C:
        def execute(self, *a, **k):
            return self
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, msg, cap, reintentar_en=None:
                        llamadas.update(estado=estado, msg=msg, en=reintentar_en))
    res = type("R", (), {"mensaje": "No encontrado"})()
    t = {"id": 1, "fecha_compra": dt.date.today(), "datos": {"comercio": "American Eagle"}}
    worker.reintento_por_ticket_reciente(C(), t, "w", res, None)
    assert llamadas["en"] == 12 * 3600 and "todavía no tiene tu ticket" in llamadas["msg"]
    viejo = {"id": 1, "fecha_compra": dt.date.today() - dt.timedelta(days=5), "datos": {}}
    assert worker.reintento_por_ticket_reciente(C(), viejo, "w", res, None) is None
