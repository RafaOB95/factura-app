"""Estacionamientos Corsa: formulario de solicitud con la foto del ticket adjunta (la factura llega por correo)."""
from pathlib import Path

import yaml

from facturador import motor, ruteo

AQUI = Path(__file__).resolve().parent.parent / "facturador"


def test_ticket_de_corsa_llega_a_su_receta():
    comercios = yaml.safe_load((AQUI / "comercios.yaml").read_text(encoding="utf-8"))
    ticket = {"comercio": "Estacionamientos Corsa (Sams Santa Fe)", "rfc_emisor": "ECO910617F76"}
    clave, c = ruteo.elegir(ticket, comercios)
    assert c["receta"] == "estacionamientos_corsa"


def test_receta_es_solicitud_y_adjunta_la_foto():
    r = motor.cargar_receta(AQUI / "recetas" / "estacionamientos_corsa.yaml")
    assert r["solicitud"] is True and r["responde_de"] and r["plazo_respuesta"]
    assert {"adjuntar": {"name=ticket": "{ticket._foto}"}} in r["pasos"]
    assert r["emitir"][0] == {"clic": "texto=Enviar"}


def test_guardar_foto_y_resolver(tmp_path):
    ruta = motor.guardar_foto(b"\x89PNG....", tmp_path)
    assert ruta.endswith(".png") and Path(ruta).read_bytes().startswith(b"\x89PNG")
    assert motor.resolver("{ticket._foto}", {"ticket": {"_foto": ruta}}) == ruta
    assert motor.guardar_foto(b"%PDF-1", tmp_path).endswith(".pdf")
    assert motor.guardar_foto(b"\xff\xd8\xff", tmp_path).endswith(".jpg")
