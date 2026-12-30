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
    assert d == "buzon@gmail.com"           # sin «+»: hay portales que lo rechazan
    assert es_del_buzon(d) and es_del_buzon("buzon+x@gmail.com")
    assert not es_del_buzon("cliente@hotmail.com")
    monkeypatch.delenv("CORREO_USUARIO")
    assert direccion_recepcion("x") is None


def test_texto_solicitud():
    from backend.correo import texto_solicitud
    t = {"total": 230, "fecha_compra": "2026-12-08", "uso_cfdi": "G03",
         "datos": {"comercio": "Heladería", "forma_pago_sat": "01"}}
    p = {"rfc": "PEGJ800101AB1", "nombre": "JUAN PEREZ", "cp": "01000", "regimen": "612"}
    asunto, texto = texto_solicitud(t, p, "buzon+abc@gmail.com")
    assert "$230.00" in asunto and "PEGJ800101AB1" in texto and "respondiendo a este correo" in texto
    assert "Actividades Empresariales" in texto and "Efectivo" in texto and "Gastos en general" in texto


def test_cierre_por_correo(tmp_path):
    import json
    from backend.doctor import _leer_cierre
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"motivo": "por_correo", "mensaje": "La heladería factura por correo, te avisamos.",
                             "correo": "Facturas@Ejemplo.com.mx"}))
    assert _leer_cierre(f)["correo"] == "facturas@ejemplo.com.mx"
    f.write_text(json.dumps({"motivo": "por_correo", "mensaje": "La heladería factura por correo, te avisamos.",
                             "correo": "no es correo"}))
    assert "correo" not in _leer_cierre(f)


def test_texto_de_corta_la_cita():
    from email.message import EmailMessage
    from backend.correo import texto_de
    m = EmailMessage()
    m.set_content("¿Nos confirma su régimen fiscal?\n\nEl lun, 21 dic 2026 a las 16:24, Juan escribió:\n> Buen día\n> RFC: X")
    t = texto_de(m)
    assert "régimen" in t and "Buen día" not in t


def test_clasificar_usa_solo_datos(monkeypatch):
    from backend import correo
    from facturador import lector_ia
    visto = {}

    def falso(prompt, esquema, tipo="correo"):
        visto["prompt"] = prompt
        return {"tipo": "pregunta", "pregunta": "régimen", "respuesta": "Es 612.", "falta": ""}
    monkeypatch.setattr(lector_ia, "json_texto", falso)
    c = correo.clasificar("¿Cuál es su régimen?", {"total": 230, "uso_cfdi": "G03", "datos": {"forma_pago_sat": "01"}},
                          {"rfc": "PEGJ800101AB1", "nombre": "JUAN", "cp": "01000", "regimen": "612"})
    assert c["tipo"] == "pregunta" and c["respuesta"] == "Es 612."
    assert "PEGJ800101AB1" in visto["prompt"] and "Efectivo" in visto["prompt"]


def test_elegir_por_total_facturable():
    from backend.correo import elegir_ticket
    f = {"receptor": "PEGJ800101AB1", "xml": True, "total": 468.0}
    cands = [{"id": 1, "total": 484.0, "total_facturable": "468.00"}, {"id": 2, "total": 99.0}]
    assert elegir_ticket(f, cands, "PEGJ800101AB1")["id"] == 1


def test_descarta_otro_emisor():
    from backend.correo import elegir_ticket
    f = {"receptor": "PEGJ800101AB1", "xml": True, "total": 60.0, "emisor": "PAC8907264G0"}
    cands = [{"id": 1, "total": 60.0, "rfc_emisor": "ECO910617F76"}, {"id": 2, "total": 60.0, "rfc_emisor": None}]
    assert elegir_ticket(f, cands, "PEGJ800101AB1")["id"] == 2


def test_envia_todas_las_facturas_pendientes(monkeypatch):
    """30/dic/2026: uuid_sat llega de la base como uuid.UUID y `[:8]` tronaba después del primer envío: solo salía una
    factura por vuelta y quedaba un error que nadie veía."""
    import uuid
    from backend import correo
    enviados, marcados = [], []

    class SMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def login(self, *a): pass
        def send_message(self, m): enviados.append(m["To"])

    class Conn:
        def execute(self, q, a=None):
            if "envio_desde" in q:
                return type("R", (), {"fetchone": lambda s: {"valor": "2026-12-21"}})()
            if q.strip().startswith("select f.*"):
                fila = lambda i: {"tid": i, "datos": {"comercio": "X"}, "destino": "papa@ejemplo.mx", "uuid_sat": uuid.uuid4(),
                                  "total": 10, "pdf_path": None, "xml_path": None}
                return type("R", (), {"fetchall": lambda s: [fila(1), fila(2)]})()
            marcados.append(a[0])
    monkeypatch.setenv("CORREO_USUARIO", "buzon@gmail.com")
    monkeypatch.setenv("CORREO_CLAVE", "x")
    monkeypatch.setattr(correo.smtplib, "SMTP_SSL", SMTP)
    assert correo.enviar_pendientes(Conn(), None, log=lambda m: None) == 2
    assert len(enviados) == 2 and marcados == [1, 2]
