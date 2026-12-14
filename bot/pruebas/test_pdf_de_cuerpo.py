import base64

from facturador.motor import _pdf_de_cuerpo

PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"


def test_pdf_directo():
    assert _pdf_de_cuerpo(PDF) == PDF


def test_pdf_con_basura_antes():
    assert _pdf_de_cuerpo(b"\xef\xbb\xbf\n" + PDF) == PDF


def test_pdf_en_base64_y_data_uri():
    b64 = base64.b64encode(PDF)
    assert _pdf_de_cuerpo(b64) == PDF
    assert _pdf_de_cuerpo(b"data:application/pdf;base64," + b64) == PDF


def test_html_no_es_pdf():
    assert _pdf_de_cuerpo(b"<html><body>Preguntas frecuentes</body></html>") is None
    assert _pdf_de_cuerpo(b"") is None
