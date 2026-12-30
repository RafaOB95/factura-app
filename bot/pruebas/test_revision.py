import io

from PIL import Image

from backend import revision
from backend.revision import reducir


def test_reduce_foto_grande():
    im = Image.new("RGB", (4000, 3000), "white")
    b = io.BytesIO(); im.save(b, "JPEG")
    out, tipo = reducir(b.getvalue())
    assert tipo == "image/jpeg" and max(Image.open(io.BytesIO(out)).size) == 1800


def test_pdf_pasa_igual():
    out, tipo = reducir(b"%PDF-1.4 algo")
    assert tipo == "application/pdf" and out == b"%PDF-1.4 algo"


# ------------------------------------------------------------ segundo nivel: Claude desde la nube

class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, args=()):
        self.sql.append((q, args))
        return self


def _estado(c):
    return next(a[0] for q, a in c.sql if "revision_estado" in q)


def test_sin_llave_lo_deja_escrito(monkeypatch):
    monkeypatch.delenv("REVISION_URL", raising=False)
    c = Conn()
    assert not revision.pedir(c, {"id": "x"}, "no pudo")
    assert "sin configurar" in _estado(c)


def test_pide_y_registra(monkeypatch):
    monkeypatch.setenv("REVISION_URL", "https://api.anthropic.com/v1/claude_code/routines/r/fire")
    monkeypatch.setenv("REVISION_TOKEN", "x")
    textos = []
    monkeypatch.setattr(revision.httpx, "post", lambda url, **k: textos.append(k["json"]["text"])
                        or type("R", (), {"status_code": 200})())
    c = Conn()
    assert revision.pedir(c, {"id": "t1", "estado": "manual", "comercio": "Cinemex"}, "no avanzó")
    assert "t1" in textos[0] and "no avanzó" in textos[0]
    assert _estado(c).startswith("ok") and any("revision_pedida" in q for q, _ in c.sql)


def test_si_la_llamada_falla_no_se_calla(monkeypatch):
    monkeypatch.setenv("REVISION_URL", "https://x/fire")
    monkeypatch.setenv("REVISION_TOKEN", "x")
    monkeypatch.setattr(revision.httpx, "post", lambda url, **k: type("R", (), {"status_code": 429})())
    c = Conn()
    assert not revision.pedir(c, {"id": "t1"}, "")
    assert _estado(c).startswith("error: HTTP 429") and any("revision_fallo" in q for q, _ in c.sql)


def test_nadie_llama_funciones_que_ya_no_existen():
    """18/dic/2026: se borró revision.pedir y el worker la siguió llamando dentro de un `except: pass`; Claude dejó de
    entrar solo 12 días sin que nadie lo notara. Aquí truena si un módulo del bot usa algo que otro ya no tiene."""
    import ast
    import importlib
    from pathlib import Path
    raiz = Path(__file__).resolve().parents[1]
    faltan = []
    for paquete in ("backend", "facturador"):
        for f in (raiz / paquete).glob("*.py"):
            arbol = ast.parse(f.read_text(encoding="utf-8"))
            mods = {}
            for n in ast.walk(arbol):
                if isinstance(n, ast.ImportFrom) and (n.level == 1 and not n.module or n.module in ("backend", "facturador")):
                    base = n.module or paquete
                    for a in n.names:
                        if (raiz / base / f"{a.name}.py").exists():
                            mods[a.asname or a.name] = importlib.import_module(f"{base}.{a.name}")
            propios = {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            for n in ast.walk(arbol):
                if (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in mods
                        and n.value.id not in propios and not hasattr(mods[n.value.id], n.attr)):
                    faltan.append(f"{paquete}/{f.name}:{n.lineno} {n.value.id}.{n.attr}")
    assert not faltan, faltan
