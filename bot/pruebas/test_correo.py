from email.message import EmailMessage
import io
import zipfile

from backend.correo import adjuntos, elegir_ticket


def _msg(*partes):
    m = EmailMessage()
    m["Subject"] = "Factura"
    m.set_content("hola")
    for nombre, datos, tipo in partes:
        mt, st = tipo.split("/")
        m.add_attachment(datos, maintype=mt, subtype=st, filename=nombre)
    return m


def test_adjuntos_xml_pdf_y_zip():
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("carpeta/F1.xml", b"<x/>")
        f.writestr("F1.pdf", b"%PDF")
    m = _msg(("a.xml", b"<y/>", "text/xml"), ("b.zip", z.getvalue(), "application/zip"),
             ("logo.png", b"png", "image/png"))
    nombres = sorted(n for n, _ in adjuntos(m))
    assert nombres == ["F1.pdf", "F1.xml", "a.xml"]


def test_elegir_ticket():
    f = {"uuid": "X", "receptor": "PEGJ800101AB1", "emisor": "RAD161031RK1", "total": 73.0, "xml": True}
    cands = [{"id": 1, "total": 73, "rfc_emisor": "RAD161031RK1"}, {"id": 2, "total": 60, "rfc_emisor": None}]
    assert elegir_ticket(f, cands, "PEGJ800101AB1")["id"] == 1
    assert elegir_ticket(f, cands, "AAA010101AAA") is None          # otro receptor
    dos = cands + [{"id": 3, "total": 73, "rfc_emisor": "OTRO010101AAA"}]
    assert elegir_ticket(f, dos, "PEGJ800101AB1")["id"] == 1        # desempata por emisor
    sin = [{"id": 4, "total": 73, "rfc_emisor": None}, {"id": 5, "total": 73, "rfc_emisor": None}]
    assert elegir_ticket(f, sin, "PEGJ800101AB1") is None           # dos iguales: no se adivina


def test_direccion_recepcion(monkeypatch):
    from backend.correo import direccion_recepcion, es_del_buzon
    monkeypatch.setenv("CORREO_USUARIO", "buzon@gmail.com")
    d = direccion_recepcion("cecc8138-0261-4908-83c7-49f19388a25c")
    assert d == "buzon+cecc8138@gmail.com"
    assert es_del_buzon(d) and es_del_buzon("buzon@gmail.com")
    assert not es_del_buzon("cliente@hotmail.com")
    monkeypatch.delenv("CORREO_USUARIO")
    assert direccion_recepcion("x") is None
