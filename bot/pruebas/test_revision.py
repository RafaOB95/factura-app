from backend import revision


class Conn:
    def __init__(self): self.sql = []
    def execute(self, q, args=()): self.sql.append((q, args))


def test_sin_llave_no_hace_nada(monkeypatch):
    monkeypatch.delenv("REVISION_URL", raising=False)
    assert not revision.pedir(Conn(), {"id": "x", "datos": {}}, "manual", "falló")


def test_pide_una_vez_y_solo_en_fallas(monkeypatch):
    monkeypatch.setenv("REVISION_URL", "https://api.anthropic.com/v1/claude_code/routines/r/fire")
    monkeypatch.setenv("REVISION_TOKEN", "sk-ant-oat01-x")
    llamadas = []
    monkeypatch.setattr(revision.httpx, "post", lambda url, **k: llamadas.append(k["json"]["text"]) or type("R", (), {"status_code": 200})())
    c = Conn()
    assert revision.pedir(c, {"id": "t1", "datos": {"comercio": "Cinemex"}}, "manual", "no avanzó")
    assert "t1" in llamadas[0] and c.sql
    assert not revision.pedir(Conn(), {"id": "t1", "datos": {"revision_pedida": "ya"}}, "manual", "")
    assert not revision.pedir(Conn(), {"id": "t2", "datos": {}}, "facturado", "")
    assert not revision.pedir(Conn(), {"id": "t3", "datos": {"duplicado_de": "t0"}}, "rechazado", "")
    assert len(llamadas) == 1
