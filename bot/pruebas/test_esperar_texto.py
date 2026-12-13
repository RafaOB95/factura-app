import pytest

from facturador import motor
from facturador.motor import PortalError, Resultado


class _Pagina:
    def __init__(self, textos):
        self.textos = list(textos)

    def inner_text(self, _):
        return self.textos.pop(0) if len(self.textos) > 1 else self.textos[0]


def _correr(page, arg):
    motor._ejecutar_accion(page, {"esperar_texto": arg}, {}, Resultado("", "x"), None)


def test_esperar_texto_acepta_segundos_y_textos(monkeypatch):
    monkeypatch.setattr(motor.time, "sleep", lambda s: None)
    _correr(_Pagina(["verificar", "verificar", "Finalizado con éxito"]),
            {"textos": ["Finalizado con éxito"], "segundos": 5})


def test_esperar_texto_reto_recaptcha_pide_usuario(monkeypatch):
    monkeypatch.setattr(motor, "_reto_recaptcha_visible", lambda page: True)
    with pytest.raises(motor.RequiereUsuario):
        _correr(_Pagina(["verificar"]), {"textos": ["listo"], "segundos": 0.3})


def test_esperar_texto_falla_si_no_aparece():
    with pytest.raises(PortalError):
        _correr(_Pagina(["verificar"]), {"textos": ["listo"], "segundos": 0.3})
