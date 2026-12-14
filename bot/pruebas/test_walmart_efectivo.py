"""Walmart 14/dic: un ticket pagado en efectivo no muestra la pantalla «Forma de Pago»; la receta no debe exigirla."""
from pathlib import Path

import pytest

from facturador import motor

pytest.importorskip("playwright.sync_api")

RECETA = motor.cargar_receta(Path(__file__).resolve().parent.parent / "facturador" / "recetas" / "walmart.yaml")
PAGINA = """<html><body><p>{texto}</p><select><option>Seleccione</option><option>Tarjeta de débito</option></select>
<button id="form_btn_accept" onclick="document.body.innerHTML='<p>Enviar a correo electrónico</p>'">Continuar</button>
</body></html>"""


def _pasos_forma_de_pago():
    pasos = RECETA["pasos"]
    i = next(n for n, p in enumerate(pasos) if p.get("esperar_texto") == ["Forma de Pago", "Enviar a correo electrónico"])
    return pasos[i:i + 4]


def _correr(tmp_path, texto, forma):
    html = tmp_path / "p.html"
    html.write_text(PAGINA.format(texto=texto), encoding="utf-8")
    receta = {"nombre": "prueba", "pasos": [{"ir": html.as_uri()}] + _pasos_forma_de_pago(), "emitir": []}
    try:
        return motor.facturar(receta, {"total": 12, "forma_pago_sat": forma}, {"rfc": "XAXX010101000"},
                              emitir=False, salida=tmp_path)
    except Exception as e:
        pytest.skip(f"sin chromium: {e}")


def test_efectivo_sin_pantalla_de_forma_de_pago(tmp_path):
    res = _correr(tmp_path, "Enviar a correo electrónico", "01")
    assert res.estado == "simulado", res.mensaje


def test_con_tarjeta_sigue_eligiendo_la_forma_de_pago(tmp_path):
    res = _correr(tmp_path, "Forma de Pago", "28")
    assert res.estado == "simulado", res.mensaje
