"""Interfactura (Alsea): el pie del portal dice «tu forma de pago es incorrecta» y no debe contar como rechazo."""
import re
from pathlib import Path

import yaml

RECETA = Path(__file__).resolve().parent.parent / "facturador" / "recetas" / "interfactura.yaml"

PIE = ("Si tienes problemas para facturar o tu forma de pago es incorrecta, da Clic Aquí\n\n"
       "Para ver tu factura en pantalla, se recomienda una resolución de 1024x768.")


def _patrones():
    pasos = yaml.safe_load(RECETA.read_text(encoding="utf-8"))["pasos"]
    return next(p["error_si_texto"] for p in pasos if "error_si_texto" in p)


def _rechaza(texto):
    return any(re.search(p, texto, re.I) for p in _patrones())


def test_pie_no_es_rechazo():
    assert not _rechaza(PIE)


def test_datos_incorrectos_si_es_rechazo():
    assert _rechaza("El número de ticket es incorrecto.")
    assert _rechaza("Ticket no encontrado.")
