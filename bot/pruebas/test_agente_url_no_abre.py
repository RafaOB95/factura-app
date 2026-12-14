"""14/dic (Estacionamientos Santa Teresa): el ticket no trae portal, la IA probó una URL que no existe y el
error de red de Playwright (no es TimeoutError) tumbaba toda la corrida sin dejarle probar otra."""
import http.server
import socket
import threading
from types import SimpleNamespace

from facturador import agente

PAGINA = "<html><body><h1>Facturación Estacionamientos</h1></body></html>"


def _servir(tmp_path) -> str:
    (tmp_path / "index.html").write_text(PAGINA, encoding="utf-8")

    class Callado(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(tmp_path), **k)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Callado)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_port}/index.html"


def _puerto_cerrado() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    puerto = s.getsockname()[1]
    s.close()
    return puerto


class ClienteFalso:
    """Responde con herramientas fijas y guarda lo que el agente le regresó."""

    def __init__(self, guion):
        self.guion, self.vistos = list(guion), []
        self.messages = self

    def create(self, **kw):
        self.vistos.append(kw["messages"][-1])
        nombre, entrada = self.guion.pop(0)
        uso = SimpleNamespace(type="tool_use", id=f"t{len(self.vistos)}", name=nombre, input=entrada)
        return SimpleNamespace(content=[uso], usage=None)


def test_url_que_no_abre_se_le_dice_al_modelo(tmp_path):
    buena = _servir(tmp_path)
    mala = f"http://127.0.0.1:{_puerto_cerrado()}/facturacion"
    cliente = ClienteFalso([
        ("ir", {"url": mala}),
        ("ir", {"url": buena}),
        ("terminar", {"estado": "no_puedo", "mensaje": "prueba"}),
    ])
    ticket = {"comercio": "Estacionamientos de prueba", "folio": "123", "total": 187, "fecha": "2026-12-07"}
    perfil = {"rfc": "XAXX010101000", "nombre": "PRUEBA", "cp": "01000", "regimen": "616", "correo": "a@b.mx"}
    res, receta, _ = agente.facturar_con_agente(cliente, ticket, perfil, emitir=False, salida=tmp_path / "out",
                                                log=lambda m: None)
    # El agente siguió: el modelo vio el fallo, abrió la URL buena y terminó él mismo
    assert len(cliente.vistos) == 3
    fallo = cliente.vistos[1]["content"][0]["content"]
    assert "esa URL no abre" in fallo
    assert res.datos["url_final"] == buena
    assert res.datos["pasos_agente"] == [{"ir": buena}]
