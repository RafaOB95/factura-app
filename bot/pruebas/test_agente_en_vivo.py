"""30/dic/2026: por qué la IA casi nunca terminaba un portal nuevo (McDonald's, Remolkito, Starbucks)."""
import base64
import http.server
import json
import threading
from types import SimpleNamespace

from facturador import agente, cliente_pro

PAGINA = """<html><body><h1>Facturación</h1><p>Conforme a la regla 2.7.1.21 de la RMF</p>
<input id="rfc" placeholder="RFC"><input id="nombre" placeholder="Nombre"><input id="folio" placeholder="Ticket">
<p id="extra">%s</p><button id="emitir" onclick="document.body.innerHTML='<h1>Factura generada con éxito</h1>'">Facturar</button>
</body></html>"""
PERFIL = {"rfc": "XAXX010101000", "nombre": "PRUEBA PRUEBA", "cp": "01000", "regimen": "616", "correo": "a@b.mx", "uso_cfdi": "G03"}
TICKET = {"comercio": "Café", "ticket": "123456", "total": 249, "fecha": "2026-12-29"}
LLENAR = [("llenar", {"ref": "e0", "valor": "{perfil.rfc}"}), ("llenar", {"ref": "e1", "valor": "{perfil.nombre}"}),
          ("llenar", {"ref": "e2", "valor": "{ticket.ticket}"})]
EMITIR = ("antes_de_emitir", {"ref": "e3", "resumen": "listo", "nombre_comercio": "Café"})
LISTO = ("terminar", {"estado": "listo", "mensaje": "factura generada"})


def _servir(tmp_path, extra="") -> str:
    (tmp_path / "index.html").write_text(PAGINA % extra, encoding="utf-8")

    class Callado(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(tmp_path), **k)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Callado)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_port}/index.html"


class Falso:
    def __init__(self, guion):
        self.guion, self.vistos, self.messages = list(guion), [], self

    def create(self, **kw):
        self.vistos.append(kw["messages"][-1]["content"])
        paso = self.guion.pop(0)
        if isinstance(paso, Exception):
            raise paso
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id="t", name=paso[0], input=paso[1])], usage=None)


def _correr(tmp_path, guion, extra="", **kw):
    url = _servir(tmp_path, extra)
    kw.setdefault("emitir", False)
    kw.setdefault("autorizar", lambda: True)
    previa = kw.pop("previa", None)
    if previa:
        previa = {**previa, "pasos": [{"ir": url}, *previa["pasos"]]}
    return agente.facturar_con_agente(Falso(guion), {**TICKET, "portal": url}, PERFIL, salida=tmp_path / "out",
                                      log=lambda m: None, receta_previa=previa, **kw)


def test_portal_que_no_ensena_importes_se_emite_y_se_aprende(tmp_path):
    res, receta, _ = _correr(tmp_path, [*LLENAR, EMITIR, LISTO])
    assert res.estado == "emitido"
    assert receta["total_no_se_muestra"] and not any("verificar_total" in p for p in receta["pasos"])


def test_si_ensena_otro_importe_no_se_emite(tmp_path):
    res, receta, _ = _correr(tmp_path, [*LLENAR, EMITIR], extra="Total: $999.00")
    assert res.estado == "simulado" and res.fase != "emitir"
    assert "total_no_se_muestra" not in receta and any("verificar_total" in p for p in receta["pasos"])


def test_sin_numero_de_ticket_no_basta(tmp_path):
    res, _, _ = _correr(tmp_path, [*LLENAR[:2], EMITIR])
    assert res.estado == "simulado" and res.fase != "emitir"


def test_si_lo_aprendido_falla_sigue_en_vivo(tmp_path):
    previa = {"pasos": [{"llenar": {"#rfc": "{perfil.rfc}"}}, {"clic": "#boton_que_ya_no_existe"}, {"verificar_total": True}],
              "emitir": [{"clic": "#emitir"}], "estado": "simulada"}
    res, receta, _ = _correr(tmp_path, [*LLENAR[1:], EMITIR, LISTO], previa=previa, emitir=True)
    assert res.estado == "emitido", (res.mensaje, res.bitacora)
    assert "boton_que_ya_no_existe" not in json.dumps(receta)
    assert any("repitiendo lo aprendido falló" in b for b in res.bitacora)


def test_la_causa_real_queda_en_el_diagnostico(tmp_path):
    res, _, _ = _correr(tmp_path, [RuntimeError("claude -p falló: Claude AI usage limit reached|1767")])
    assert res.estado == "error" and "usage limit" in " ".join(res.bitacora)
    assert res.datos["sin_ia"] and "usage" not in res.mensaje


def test_importes():
    for t in ("Total $12", "Total: 1,047.69", "1047,69", "TOTAL 248.00 MXN"):
        assert agente.IMPORTE.search(t), t
    for t in ("regla 2.7.1.21 de la RMF", "29/12/2026", "folio 123456789", "Tel. 55 1234 5678", "versión 4.0"):
        assert not agente.IMPORTE.search(t), t


def test_con_el_plan_el_agente_si_ve_la_pantalla():
    llamadas = []

    def correr(cmd, **kw):
        llamadas.append((cmd, kw["input"]))
        return SimpleNamespace(stdout=json.dumps({"session_id": "s", "structured_output": {
            "herramienta": "clic", "entrada": {"ref": "e1"}}}), stderr="")
    c = cliente_pro.ClienteClaudeCode(correr=correr)
    img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(b"PNG").decode()}}
    r = c.create(system="s", tools=[], messages=[{"role": "user", "content": [{"type": "tool_result", "content": [img]}]}])
    cmd, prompt = llamadas[0]
    ruta = next(x for x in prompt.split() if x.startswith(c._tmp.name)).rstrip(".")
    assert open(ruta, "rb").read() == b"PNG" and r.content[0].name == "clic"
    assert "Read" not in cmd[cmd.index("--disallowedTools") + 1].split(",")
    assert cmd[cmd.index("--allowedTools") + 1] == f"Read(/{c._tmp.name}/**)"   # solo esa carpeta
