"""30/dic/2026 (El Bajío): el portal generó la factura pero no se bajaron el PDF y el XML. Con cada corrección el ticket volvía
completo a la fila, y repetir los pasos aprendidos daba otra vez clic en «Generar». Si el portal ya la confirmó, solo se baja."""
from pathlib import Path

import pytest

from backend import worker
from facturador import motor

MSJ = "Tu factura ya se generó en el portal (folio A1, por $855.00), pero no pude descargar el PDF ni el XML desde aquí."


@pytest.mark.parametrize("mensaje,si", [
    (MSJ, True), ("La factura fue emitida con folio 12; falta el archivo.", True), ("El CFDI ya está timbrado.", True),
    ("No se generó la factura: el portal marcó error.", False), ("No sé si la factura se generó.", False),
    ("La factura no fue generada", False), ("no se pudo generar la factura", False), ("el portal está lento", False), (None, False)])
def test_reconoce_cuando_el_portal_la_confirmo(mensaje, si):
    assert worker.factura_ya_generada(mensaje) is si


@pytest.fixture
def caso(monkeypatch, tmp_path):
    """Corre bajar_generada con una receta; anota qué se ejecutó y en qué quedó el ticket."""
    def correr(receta, res=None, comercio=True):
        hecho = []
        archivo = tmp_path / "f.xml"
        archivo.write_text("x")
        salida = motor.Resultado(estado=(res or "error"), receta="r", mensaje="", archivos=[str(archivo)] if res else [])
        monkeypatch.setattr(motor, "recuperar", lambda *a, **k: hecho.append("recuperar") or salida)
        monkeypatch.setattr(motor, "facturar", lambda *a, emitir, **k: hecho.append(f"facturar emitir={emitir}") or salida)
        monkeypatch.setattr(worker.agente, "facturar_con_agente", lambda *a, **k: pytest.fail("no debe entrar el agente"))
        monkeypatch.setattr(worker, "diagnosticar", lambda *a, **k: None)
        monkeypatch.setattr(worker, "llamar_doctor", lambda *a: hecho.append("doctor"))
        monkeypatch.setattr(worker, "guardar_factura", lambda *a, **k: hecho.append("guardada") or "facturado")
        monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, m=None, *a, **k: hecho.append(m) or estado)
        t = {"id": "t1", "datos": {"generada": {"mensaje": MSJ}, "total": 940.5}}
        c = {"clave": "x", "receta_json": receta, "variables": {}} if comercio else None
        return worker.bajar_generada(None, None, t, "w", {}, {}, c, Path("."), True), hecho
    return correr


APRENDIDA = {"pasos": [{"ir": "https://x.mx"}], "emitir": [{"clic": "texto=GENERAR"}], "estado": "simulada"}


def test_sin_forma_de_bajarla_se_queda_en_revision_sin_tocar_el_portal(caso):
    assert caso(APRENDIDA) == ("manual", [MSJ])
    assert caso(None, comercio=False) == ("manual", [MSJ])


def test_se_baja_con_recuperar_o_si_ya_facturado_y_nunca_emite(caso):
    assert caso({**APRENDIDA, "recuperar": [{"ir": "x"}]}, "recuperado") == ("facturado", ["recuperar", "guardada"])
    sabe = {**APRENDIDA, "pasos": [{"si_ya_facturado": {"texto": "Descargar", "descargar": {}}}]}
    assert caso(sabe, "emitido") == ("facturado", ["facturar emitir=False", "guardada"])
    # el portal no la mostró: se detuvo antes de emitir y ahí se queda
    assert caso(sabe, "simulado") == ("manual", ["facturar emitir=False", "doctor", MSJ])
    assert caso({**APRENDIDA, "recuperar": [{"ir": "x"}]}) == ("manual", ["recuperar", "doctor", MSJ])


def test_el_candado_va_antes_que_cualquier_camino_que_emite():
    fuente = Path(worker.__file__).read_text(encoding="utf-8")
    uno = fuente[fuente.index("def procesar_uno("):]
    assert uno.index("return bajar_generada(") < uno.index("agente.facturar_con_agente(") < uno.index("motor.facturar_probando(")
