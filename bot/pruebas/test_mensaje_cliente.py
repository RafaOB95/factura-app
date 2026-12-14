"""14/dic: al cliente no se le muestran detalles internos («ajustando el portal», selectores, recetas)."""
from backend.worker import mensaje_cliente


def test_oculta_lo_tecnico():
    for m in ["el portal no mostró: ['Forma de Pago']; el último clic fue en <button> «Continuar»",
              "estamos ajustando el portal de Deprisa", "no encontré '#invoice_pdf_iframe' en la página"]:
        assert "portal no aceptó" in mensaje_cliente(m)


def test_deja_lo_claro_del_portal():
    assert mensaje_cliente("Ticket no encontrado, verifique el número") == "Ticket no encontrado, verifique el número"
    assert mensaje_cliente(None) == ""
