import json

from backend import doctor


def _escribir(tmp_path, d):
    p = tmp_path / "cierre.json"; p.write_text(json.dumps(d), encoding="utf-8"); return p


def test_cierre_valido(tmp_path):
    c = doctor._leer_cierre(_escribir(tmp_path, {"motivo": "por_correo",
        "mensaje": "Heladerías Santa Clara no tiene portal. Pide tu factura en la sucursal."}))
    assert c["motivo"] == "por_correo" and c["mensaje"].startswith("Heladerías")


def test_cierre_rechaza_texto_interno_o_motivo_raro(tmp_path):
    assert doctor._leer_cierre(_escribir(tmp_path, {"motivo": "sin_portal", "mensaje": "El bot no encontró la receta."})) == {}
    assert doctor._leer_cierre(_escribir(tmp_path, {"motivo": "firewall", "mensaje": "No se puede facturar este ticket."})) == {}
    assert doctor._leer_cierre(tmp_path / "no_existe.json") == {}
