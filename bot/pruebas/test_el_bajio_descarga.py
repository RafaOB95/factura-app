"""El Bajío 30/dic/2026: la factura se generó pero no se bajó, porque «DESCARGAR PDF/XML» son enlaces data:…;base64 y
`page.request.get` no los soporta."""
import base64
from pathlib import Path

from facturador import motor

RECETAS = Path(motor.__file__).parent / "recetas"


class _Pagina:   # un data: nunca debe pedirse por red
    @property
    def request(self):
        raise AssertionError("no debe pedir un data: por red")


def test_enlace_data_base64_se_decodifica():
    cuerpo = b"<?xml version='1.0'?><cfdi:Comprobante/>"
    href = "data:text/xml;base64," + base64.b64encode(cuerpo).decode()
    assert motor._cuerpo_de_enlace(_Pagina(), href) == cuerpo


def test_enlace_data_sin_base64():
    assert motor._cuerpo_de_enlace(_Pagina(), "data:text/plain,a%20b") == b"a b"


def test_receta_el_bajio_sabe_recuperar_y_el_ticket_la_usa():
    import yaml
    receta = motor.cargar_receta(RECETAS / "el_bajio.yaml")
    assert receta["recuperar"] and not any("emitir" in p for p in receta["recuperar"])
    comercios = yaml.safe_load((RECETAS.parent / "comercios.yaml").read_text(encoding="utf-8"))
    assert comercios["el_bajio"]["receta"] == "el_bajio"
    assert "CVI010928E14" in comercios["el_bajio"]["rfc"]
