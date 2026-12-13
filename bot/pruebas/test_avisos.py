"""Avisos al celular: llaves VAPID que se crean solas y envío que nunca tumba al bot."""
import pytest

from backend import avisos

pytest.importorskip("pywebpush")


class Conn:
    def __init__(self):
        self.cfg, self.subs, self.borradas = {}, [], []

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        class R:
            def __init__(self, filas): self.filas = filas
            def fetchone(self): return self.filas[0] if self.filas else None
            def fetchall(self): return self.filas
        if s.startswith("insert into app_config"):
            self.cfg.setdefault("vapid_privada", params[0]); self.cfg.setdefault("vapid_publica", params[1])
            return R([])
        if "from app_config where clave = 'vapid_publica'" in s:
            return R([{"valor": self.cfg["vapid_publica"]}] if "vapid_publica" in self.cfg else [])
        if "from app_config where clave = 'vapid_privada'" in s:
            return R([{"valor": self.cfg["vapid_privada"]}] if "vapid_privada" in self.cfg else [])
        if s.startswith("delete from push_suscripciones"):
            self.borradas.append(params[0]); return R([])
        if "from push_suscripciones" in s:
            return R(self.subs)
        raise AssertionError(s)


def test_llaves_se_crean_una_vez():
    c = Conn()
    a = avisos.asegurar_llaves(c)
    assert len(a) == 87 and avisos.asegurar_llaves(c) == a      # punto P-256 sin comprimir, base64url


def test_suscripcion_vencida_se_borra(monkeypatch):
    import pywebpush

    class Resp:
        status_code = 410

    def falla(*a, **k):
        raise pywebpush.WebPushException("gone", response=Resp())
    monkeypatch.setattr(pywebpush, "webpush", falla)
    c = Conn()
    c.subs = [{"id": "s1", "endpoint": "https://x", "p256dh": "k", "auth": "a"}]
    assert avisos.avisar_usuario(c, "u1", "Hola", "cuerpo", "t1", accion="resolver") == 0
    assert c.borradas == ["s1"]


def test_sin_usuario_no_hace_nada():
    assert avisos.avisar_usuario(None, None, "x", "y") == 0


def test_android_por_fcm(monkeypatch):
    from backend import avisos
    llamadas = []
    monkeypatch.setattr(avisos, "_fcm", lambda token, *a, **k: llamadas.append(token) or True)
    monkeypatch.setattr(avisos, "_privada", lambda conn: "llave")

    class Conn:
        def execute(self, q, args=()):
            class R:
                def fetchall(self_):
                    return [("1", "fcm:TOKEN123", "fcm", "fcm")]
            return R()
    assert avisos.avisar_usuario(Conn(), "u", "Hola", "Prueba", "t1") == 1
    assert llamadas == ["TOKEN123"]


def test_fcm_sin_llave_no_manda(monkeypatch):
    from backend import avisos
    monkeypatch.delenv("FCM_CUENTA", raising=False)
    assert avisos._fcm("x", "t", "c", None, None, True) is False
