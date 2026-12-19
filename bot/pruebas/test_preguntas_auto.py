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
    assert not FALLA_PASAJERA.search("El ticket [123] no fue encontrado")
