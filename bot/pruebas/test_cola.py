"""Código a demanda: el bot solo muestra el código si el usuario está en la app."""
from datetime import datetime, timedelta, timezone
from backend import worker

AHORA = datetime.now(timezone.utc)


def test_recien_subido_cuenta_como_presente():
    assert worker.usuario_presente({"creado": AHORA - timedelta(minutes=1), "usuario_presente": None})


def test_ticket_viejo_sin_resolver_no_esta_presente():
    assert not worker.usuario_presente({"creado": AHORA - timedelta(hours=2), "usuario_presente": None})


def test_tocar_resolver_cuenta_como_presente():
    assert worker.usuario_presente({"creado": AHORA - timedelta(hours=2), "usuario_presente": AHORA})


class _Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, p=None):
        self.sql.append(q)
        return self


def test_sin_usuario_no_se_sube_el_codigo_y_queda_pendiente():
    conn = _Conn()

    class Almacen:
        def subir(self, *a):
            raise AssertionError("no debía subir la imagen")

    pedir = worker.pedir_captcha_factory(conn, Almacen(), {"id": "x", "user_id": "u",
                                                            "creado": AHORA - timedelta(hours=1)})
    assert pedir(b"png") is None
    assert any("falta_codigo = true" in q for q in conn.sql)


def test_agente_no_repite_el_mismo_fallo():
    class R:
        mensaje, bitacora, datos = "no encontré el botón Facturar", ["ok ir", "ok clic"], {}
    t = {"id": "x", "datos": {}}
    conn = _Conn()
    assert worker.registrar_intento_ia(conn, t, R()) is False      # primer fallo: se vuelve a intentar
    assert worker.registrar_intento_ia(conn, t, R()) is True       # mismo fallo otra vez: se detiene y avisa
    assert "no encontré el botón" in worker.pista_para_agente(t, None, None)


def test_solo_las_recetas_se_aplican_solas():
    from backend import doctor
    assert doctor.se_aplica_solo(["bot/facturador/recetas/parrot.yaml", "bot/facturador/comercios.yaml"])
    assert doctor.se_aplica_solo(["bot/facturador/recetas/parrot.yaml", "bot/facturador/motor.py"])
    assert not doctor.se_aplica_solo(["bot/facturador/motor.py", "bot/backend/doctor.py"])
    assert not doctor.se_aplica_solo(["bot/servidor/activar-doctor.sh"])
    assert not doctor.se_aplica_solo([])


def test_portal_del_ticket_para_el_doctor():
    from backend import doctor
    assert doctor.portal_de({"comercio_clave": "parrot", "datos": {}}) == "parrot"
    assert doctor.portal_de({"comercio_clave": None, "datos": {"portal": "https://facturacion.x.com/a"}}) == "facturacion.x.com"
    assert doctor.portal_de({"comercio_clave": None, "datos": {"comercio": "Yummy Bear "}}) == "yummy bear"
