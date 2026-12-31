"""30/dic/2026 (Patio Santa Fe): el comercio se factura desde el celular y no tiene receta. El ticket se quedaba en revisión
con «no tiene facturación automática» y el cliente nunca veía el botón del portal ni sus datos."""
from pathlib import Path

from backend import worker
from facturador import celular

C = {"clave": "x", "receta": None, "receta_json": None, "nota": None}


def test_celular_sin_receta_si_tiene_salida():
    assert not worker.sin_salida_automatica({**C, "modo": "celular"})
    assert worker.sin_salida_automatica({**C, "modo": "auto"}) and worker.sin_salida_automatica({**C, "modo": "manual"})
    assert not worker.sin_salida_automatica({**C, "modo": "auto", "receta": "oxxo"})
    assert not worker.sin_salida_automatica(None)


def test_se_revisa_antes_de_pasar_al_celular():
    fuente = Path(worker.__file__).read_text(encoding="utf-8")
    uno = fuente[fuente.index("def procesar_uno("):]
    assert uno.index("if sin_salida_automatica(c)") < uno.index("return pasar_a_celular(")


def test_van_todos_los_numeros_del_ticket_si_no_sabemos_cual_pide():
    d = {"folio": "A/17434", "ticket": "33 7 22546", "cobro": "33 25 1 17435", "total": 25}
    filas = dict(celular.datos_para_copiar(d, {"rfc": "XAXX010101000"}))
    assert (filas["Folio"], filas["Ticket"], filas["Cobro"], filas["Total"]) == ("A/17434", "33 7 22546", "33 25 1 17435", "25")
    # con las etiquetas propias del portal, solo esas
    propias = celular.datos_para_copiar({**d, "ticket": "0100332880"}, {}, "powersphere")
    assert [k for k, _ in propias].count("Ticket") == 1 and "Cobro" not in dict(propias)
