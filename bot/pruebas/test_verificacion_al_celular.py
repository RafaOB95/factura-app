"""30/dic/2026 (La Mexicana): la persona contestaba bien el reCAPTCHA en la pantalla del bot y le ponían más fotos sin
fin (5 rondas en 44 segundos). Eso no va a pasar desde el servidor: el ticket se va a su celular con sus datos."""
import json

import pytest

from backend import worker
from facturador import celular, vivo

DATOS = {"comercio": "La Mexicana (Espacia)", "folio": "2018001000001/0000123", "fecha": "2026-12-25", "total": 32,
         "forma_pago_sat": "01", "portal": "https://espacia.powersphere.energy/"}
PERFIL = {"rfc": "XAXX010101000", "nombre": "PRUEBA", "cp": "01000", "regimen": "612", "uso_cfdi": "G03", "correo": "a@b.mx"}
C = {"clave": "powersphere", "receta": "powersphere", "modo": "auto", "variables": {}, "nombre": "Power Sphere"}


class Conn:
    def __init__(self, eventos=()):
        self.eventos, self.escrito = list(eventos), []

    def execute(self, q, a=None):
        self.q = q
        self.escrito.append((" ".join(q.split()), a))
        return self

    def fetchone(self):
        return {"vivo_eventos": self.eventos.pop(0)} if "vivo_eventos" in self.q and self.eventos else None


class Pagina:
    viewport_size = {"width": 1280, "height": 800}

    def screenshot(self, **k):
        return b"jpg"

    def wait_for_timeout(self, ms):
        pass


class Almacen:
    def subir(self, *a):
        pass


@pytest.fixture
def reloj(monkeypatch):
    """Cada vuelta del bot avanza 10 s, sin esperar de verdad."""
    t = [0.0]
    monkeypatch.setattr(worker.time, "time", lambda: t[0])
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    monkeypatch.setattr(Pagina, "screenshot", lambda self, **k: t.__setitem__(0, t[0] + 10) or b"jpg")
    monkeypatch.setattr(worker, "a_quien_avisar", lambda conn, t: ([], False))
    monkeypatch.setattr(worker, "usuario_presente", lambda t: True)
    monkeypatch.setattr(vivo, "aplicar", lambda page, ev: ev["tipo"] if ev["tipo"] in ("listo", "no_se_puede") else None)
    return t


def _vivo(monkeypatch, eventos, pasa_en=None, reloj=None):
    info = {"tipo": "google.com", "caja": {"x": 0, "y": 0, "width": 400, "height": 580}, "botones": []}
    monkeypatch.setattr(vivo, "detectar", lambda page: None if pasa_en is not None and reloj[0] >= pasa_en else info)
    f = worker.vivo_factory(Conn(eventos), Almacen(), {"id": "t", "user_id": "u", "datos": DATOS})
    return f, f(Pagina(), info)


CLIC = {"tipo": "clic", "x": 1, "y": 1}


def test_muchas_rondas_sin_pasar_no_espera_los_5_minutos(monkeypatch, reloj):
    f, paso = _vivo(monkeypatch, [[dict(CLIC) for _ in range(5)] for _ in range(5)])
    assert paso is False and f.no_paso == "google.com" and reloj[0] < 200


def test_no_se_puede_lo_manda_al_celular(monkeypatch, reloj):
    f, paso = _vivo(monkeypatch, [[{"tipo": "no_se_puede"}]])
    assert paso is False and f.no_paso == "google.com"


def test_si_nadie_la_toco_el_boton_sigue_ahi(monkeypatch, reloj):
    f, paso = _vivo(monkeypatch, [])
    assert paso is False and f.no_paso is None and reloj[0] >= 300


def test_si_pasa_sigue_normal(monkeypatch, reloj):
    f, paso = _vivo(monkeypatch, [[dict(CLIC) for _ in range(6)]], pasa_en=50, reloj=reloj)
    assert paso is True and f.no_paso is None


def test_el_ticket_queda_con_portal_y_datos_como_los_pide(monkeypatch):
    fin = []
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, msj=None, *a, **k: fin.append((estado, msj)) or estado)
    monkeypatch.setattr(worker.avisos, "avisar_usuario", lambda *a, **k: None)
    c = Conn()
    assert worker.verificacion_al_celular(c, {"id": "t", "user_id": "u", "datos": DATOS}, "w", C, PERFIL, "google.com") == "requiere_usuario"
    assert any("modo = 'celular'" in q and a == ("powersphere",) for q, a in c.escrito)   # el próximo va directo
    q, a = next((q, a) for q, a in c.escrito if "en_celular" in str(a))
    assert "falta_codigo = false" in q and "- 'vivo'" in q      # si no, la app volvería a pedir la verificación
    ec = json.loads(a[0])["en_celular"]
    copiar = dict(ec["copiar"])
    assert ec["portal"] == DATOS["portal"] and ec["guion"] is None
    assert copiar["Estacionamiento"] == "La Mexicana" and copiar["Ticket"] == "0000123" and copiar["Forma de pago"] == "Efectivo"
    assert "Folio" not in copiar and copiar["Correo"] == "a@b.mx"
    assert fin == [("requiere_usuario", worker.MENSAJE_CELULAR_COPIAR)]


def test_los_demas_portales_copian_lo_de_siempre():
    assert dict(celular.datos_para_copiar(DATOS, PERFIL))["Folio"] == DATOS["folio"]
    assert dict(celular.datos_para_copiar(DATOS, PERFIL, "no_existe"))["Folio"] == DATOS["folio"]


def test_banderas_internas_no_se_ven_en_la_app():
    """La app instalada muestra cualquier dato que no sea objeto: salía «RESCATADO true» en el ticket."""
    texto = open(worker.__file__, encoding="utf-8").read()
    for bandera in ("rescatado", "reintento_corto"):
        assert f'"{bandera}": true' not in texto and f'"{bandera}\\": true' not in texto


def test_si_se_acaba_la_sesion_rentada_no_se_manda_al_celular(monkeypatch, reloj):
    """Con el plan gratis de Browserless hay menos de un minuto: quedarse sin tiempo no es «no pasó»."""
    info = {"tipo": "google.com", "caja": {"x": 0, "y": 0, "width": 400, "height": 580}, "botones": []}
    monkeypatch.setattr(vivo, "detectar", lambda page: info)
    f = worker.vivo_factory(Conn([[dict(CLIC) for _ in range(6)]]), Almacen(), {"id": "t", "user_id": "u", "datos": DATOS})
    f.hasta = 45
    assert f(Pagina(), info) is False and f.no_paso is None
    assert worker.tiempo_para_contestar(300) == "5 min" and worker.tiempo_para_contestar(47) == "40 segundos"
