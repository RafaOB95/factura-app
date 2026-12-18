"""17/dic: los códigos de seguridad los resuelve el operador (Rafa), no el cliente. Si no hay operadores, el código
se le pide al dueño del ticket como antes. Lo resuelve siempre una persona."""
from datetime import datetime, timedelta, timezone

from backend import worker


class Conn:
    def __init__(self, ops):
        self.ops, self.sql = ops, []

    def execute(self, q, args=None):
        self.sql.append((q, args))
        self._ultimo = q
        return self

    def fetchall(self):
        return [{"user_id": u} for u in self.ops] if "from operadores" in self._ultimo else []

    def fetchone(self):
        return None


def test_con_operador_avisa_al_operador_y_no_al_cliente():
    dest, por_op = worker.a_quien_avisar(Conn(["rafa"]), {"user_id": "cliente"})
    assert dest == ["rafa"] and por_op


def test_sin_operador_avisa_al_cliente():
    dest, por_op = worker.a_quien_avisar(Conn([]), {"user_id": "cliente"})
    assert dest == ["cliente"] and not por_op


def test_si_el_ticket_es_del_operador_se_lo_pide_a_el():
    dest, por_op = worker.a_quien_avisar(Conn(["rafa"]), {"user_id": "rafa"})
    assert dest == ["rafa"] and not por_op


def test_cliente_que_acaba_de_subir_no_cuenta_como_presente(monkeypatch):
    """Con operador, que el cliente acabe de subir el ticket no hace que se muestre el código (caducaría sin que
    nadie lo vea): se marca «falta el código» y se avisa al operador."""
    avisos = []
    monkeypatch.setattr(worker.avisos, "avisar_usuario", lambda conn, uid, *a, **k: avisos.append(uid) or 1)
    conn = Conn(["rafa"])
    ahora = datetime.now(timezone.utc)
    t = {"id": "x", "user_id": "cliente", "creado": ahora, "usuario_presente": None, "datos": {"comercio": "Sanborns"}}
    pedir = worker.pedir_captcha_factory(conn, almacen=None, t=t)
    assert pedir(b"png") is None
    assert avisos == ["rafa"]
    assert any("falta_codigo = true" in q for q, _ in conn.sql)


def test_operador_que_toco_resolver_si_esta_presente(monkeypatch):
    monkeypatch.setattr(worker.avisos, "avisar_usuario", lambda *a, **k: 1)

    class Almacen:
        def subir(self, ruta, *a):
            return ruta
    conn = Conn(["rafa"])
    t = {"id": "x", "user_id": "cliente", "creado": datetime.now(timezone.utc) - timedelta(hours=3),
         "usuario_presente": datetime.now(timezone.utc), "datos": {}}
    pedir = worker.pedir_captcha_factory(conn, Almacen(), t, espera_max=0)
    pedir(b"png")
    assert any("captcha_pedido = now()" in q for q, _ in conn.sql)   # se mostró la imagen
