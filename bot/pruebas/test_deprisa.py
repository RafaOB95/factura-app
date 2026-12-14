from facturador.motor import resolver


def test_recibo_del_texto_del_ticket():
    ctx = {"ticket": {"texto": "Recibo 52237\nTicket Aparc.Limitado", "ticket_aparcamiento": "025035"}}
    assert resolver("{ticket.texto|recibo_texto}", ctx) == "52237"
    assert resolver("{ticket.ticket_aparcamiento|sin_ceros}", ctx) == "25035"
