"""30/dic/2026 (El Bajío): el arreglo del doctor pasó sus pruebas pero no se publicó, porque GitHub lo rechazó en el primer
intento (otro arreglo se acababa de publicar) y no se volvía a intentar."""
from types import SimpleNamespace

import pytest

from backend import doctor


@pytest.mark.parametrize("respuestas,ok,llamadas", [
    ([200], True, 1), ([405, 409, 200], True, 3), ([405] * 9, False, 6), ([403, 200], False, 1), ([404], False, 1)])
def test_insiste_solo_cuando_github_todavia_no_puede(monkeypatch, respuestas, ok, llamadas):
    hechas = []
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setattr(doctor.httpx, "put", lambda url, **k: hechas.append(url) or SimpleNamespace(
        status_code=respuestas[len(hechas) - 1]))
    assert doctor._mezclar(5, espera=0) is ok
    assert len(hechas) == llamadas and hechas[0].endswith("/pulls/5/merge")
