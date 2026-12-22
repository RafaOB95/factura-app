"""17/dic: el doctor ve la foto del ticket y, si el OCR leyó mal un dato (OXXO: «ID de venta inválido»), escribe
.doctor/correccion.json; solo se aceptan campos leídos del papel, nunca datos del perfil ni de control."""
import json

from backend import doctor


def test_solo_campos_del_ticket(tmp_path):
    f = tmp_path / "correccion.json"
    f.write_text(json.dumps({"datos": {"id_venta": "10MEX50D203", "estado": "facturado", "rfc": "XAXX",
                                       "portal": "https://www.pinfrafacturacion.com.mx/", "total": ""}}))
    assert doctor._leer_correccion(f) == {"id_venta": "10MEX50D203", "portal": "https://www.pinfrafacturacion.com.mx/"}


def test_sin_archivo_o_roto(tmp_path):
    assert doctor._leer_correccion(tmp_path / "no.json") == {}
    (tmp_path / "x.json").write_text("{no es json")
    assert doctor._leer_correccion(tmp_path / "x.json") == {}


def test_el_doctor_puede_buscar_en_internet_y_ver_la_foto():
    fuente = open(doctor.__file__, encoding="utf-8").read()
    assert "WebSearch,WebFetch" in fuente and "ticket_1.jpg" in doctor.INSTRUCCIONES


def test_antibot_en_resumen():
    from backend.doctor import ANTIBOT
    assert ANTIBOT.search("Cloudflare bloquea el acceso del bot: «Sorry, you have been blocked»")
    assert not ANTIBOT.search("La receta ya existe y llega hasta antes de emitir.")
