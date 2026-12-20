from facturador.motor import FILTROS


def test_dominio_coincide_con_subdominio_y_ocr_pegado():
    from backend.worker import dominio_coincide
    assert dominio_coincide("0cdn.parcoapp.com", "parcoapp.com")
    assert dominio_coincide("parcoapp.com", "parcoapp.com")
    assert not dominio_coincide("noparcoapp.com", "parcoapp.com")


def test_ultimos8_hex_corrige_ocr_del_uuid():
    # El OCR leyó «47eld» (ele minúscula) en vez de «47e1d»; el portal de Parco pide los últimos 8 del UUID.
    assert FILTROS["ultimos8_hex"]("8cb4fd47-9800-47b4-8346-ff3600b47eld") == "00b47e1d"
    assert FILTROS["ultimos8_hex"]("8CB4FD47-9800-47B4-8346-FF3600B47E1D") == "00b47e1d"
    assert FILTROS["ultimos8_hex"]("ff3600b4Oe1d") == "00b40e1d"
