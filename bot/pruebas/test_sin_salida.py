"""30/dic/2026 (La Mexicana): el ticket quedó «esperándote» por la casilla «No soy un robot», pero la app no tenía nada
que mostrar. Y Six Flags: su arreglo ya estaba publicado y nadie volvía a intentar el ticket."""
import json
from pathlib import Path

import pytest

from backend import worker
from facturador import motor, vivo

RECETAS = Path(motor.__file__).parent / "recetas"
CASILLA = {"tipo": "google.com", "caja": {"x": 0, "y": 0, "width": 300, "height": 70}, "botones": []}


class Pagina:
    def wait_for_timeout(self, ms):
        pass


@pytest.fixture
def con_casilla(monkeypatch):
    monkeypatch.setattr(motor, "localizar", lambda page, sel, timeout=10: object())
    monkeypatch.setattr(vivo, "detectar", lambda page: CASILLA)


def _captcha(ctx):
    motor._ejecutar_accion(Pagina(), {"captcha": ["iframe[src*='recaptcha/api2/anchor']"]}, ctx, motor.Resultado("error", "x"), Path("."))


def test_la_casilla_se_le_muestra_a_la_persona(con_casilla):
    vistas = []
    _captcha({"_vivo": lambda page, info: vistas.append(info) or True})
    assert vistas == [CASILLA]      # la resolvió una persona y la receta sigue


def test_si_nadie_la_resuelve_o_no_hay_como_mostrarla_se_detiene(con_casilla):
    for ctx in ({"_vivo": lambda page, info: False}, {}):
        with pytest.raises(motor.RequiereUsuario):
            _captcha(ctx)


def test_receta_a_medias():
    r = worker.receta_a_medias(RECETAS / "powersphere.yaml")
    assert r and "7 dígitos" in r["notas"] and r["variables"]["url"].startswith("https://")
    assert worker.receta_a_medias(RECETAS / "oxxo.yaml") is None
    assert worker.receta_a_medias(RECETAS / "no_existe.yaml") is None


class Conn:
    """Devuelve `tickets` en la primera consulta y guarda lo que se escribe."""
    def __init__(self, tickets):
        self.tickets, self.escrito, self.ultima = tickets, [], ""

    def execute(self, q, a=None):
        self.ultima = q
        if q.lstrip().lower().startswith("update"):
            self.escrito.append((q, a))
        return self

    def fetchall(self):
        return self.tickets if "from tickets" in self.ultima else []

    def fetchone(self):
        return {"rfc": "XAXX010101000", "nombre": "PRUEBA", "cp": "01000", "regimen": "616", "correo": "a@b.mx"}


def _ticket(**datos):
    return {"id": "11111111", "perfil_id": "p", "uso_cfdi": "G03", "datos": {"comercio": "La Mexicana", "total": 32, **datos}}


def test_rescate_primero_reintenta_y_luego_da_el_portal(monkeypatch):
    monkeypatch.setattr(worker.correo, "direccion_recepcion", lambda _: "x@y.mx")
    c = Conn([_ticket(portal="https://espacia.powersphere.energy/")])
    assert worker.rescatar_sin_salida(c) == 1
    assert "'en_cola'" in c.escrito[0][0] and "rescatado" in c.escrito[0][0]
    c = Conn([_ticket(portal="espacia.powersphere.energy", rescatado=True)])
    worker.rescatar_sin_salida(c)
    q, a = c.escrito[0]
    ec = json.loads(a[1])
    assert "en_celular" in q and ec["portal"] == "https://espacia.powersphere.energy" and ["RFC", "XAXX010101000"] in ec["copiar"]
    c = Conn([_ticket(rescatado=True)])       # sin portal que abrir: lo ve el doctor, no el cliente
    worker.rescatar_sin_salida(c)
    assert "'manual'" in c.escrito[0][0]


def test_se_reintenta_cuando_llega_su_receta(monkeypatch):
    six = {"clave": "six_flags", "receta": "six_flags", "receta_json": None, "modo": "auto"}
    for comercio, veces in ((six, 1), (None, 0), ({**six, "receta": None}, 0), ({**six, "modo": "manual"}, 0)):
        monkeypatch.setattr(worker, "rutear", lambda conn, t, c=comercio: c)
        c = Conn([_ticket()])
        assert worker.reintentar_con_receta_nueva(c) == veces == len(c.escrito)
    # nunca los que pudieron haberse emitido, ni los que el doctor está viendo
    assert "emisi" in c.ultima and "from facturas" in c.ultima and "'corriendo'" in c.ultima
