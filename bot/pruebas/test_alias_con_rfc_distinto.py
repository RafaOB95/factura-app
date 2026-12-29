"""Un alias en la dirección de la tienda no vuelve «suyo» el ticket si el RFC leído es de otro negocio."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lector  # noqa: E402

CALZEDONIA = ["CALZEDONIA", "CALZMEXICO SA DE CV", "RFC CAL.22072201X9",
              "LUGAR DE EXPEDICION:", "Centro SantaFe,Vasco de Quiroga 3800,Santa Fe",
              "TIQUET DE VENTA", "Total: 399.00"]


def test_calzedonia_no_cae_en_centro_santa_fe():
    d = lector.leer_texto(CALZEDONIA)
    assert d.get("comercio_clave") != "centro_santa_fe"
    assert d.get("rfc_emisor") != "ACC920109K98"


def test_alias_sin_rfc_legible_sigue_ruteando():
    clave, rfc = lector.identificar_comercio("CENTRO SANTA FE RECIBO 123", [])
    assert (clave, rfc) == ("centro_santa_fe", "ACC920109K98")
