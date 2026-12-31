"""31/dic/2026 (pedido del dueño): si sale una verificación y la persona está en la app, el portal se abre en Browserless y
la contesta ahí. El bot no la contesta en ningún navegador, y nunca se vuelve a empezar después de «Facturar»."""
import http.server
import json
import threading
import time
from types import SimpleNamespace

import pytest
from test_navegador import _remoto_en_otro_disco

from facturador import agente, motor, navegador

# Portal con verificación al continuar (o al facturar, con ?tarde): sin contestarla no deja seguir
PAGINA = """<html><body><h1>Facturación</h1><input id="folio"><button id="seguir" onclick="paso('%(a)s')">Continuar</button>
<div id="reto"></div><div id="fin"></div><script>
function reto(luego){ document.getElementById('reto').innerHTML =
  '<iframe src="/hcaptcha.com/reto" width=300 height=200></iframe><textarea name="h-captcha-response" hidden></textarea>';
  const t = setInterval(() => { if (document.querySelector('textarea').value.length > 20) { clearInterval(t);
    document.querySelector('iframe').remove(); luego(); } }, 100); }
function lista(){ document.getElementById('fin').innerHTML = '<p>Total: $249.00</p><button id="emitir" onclick="facturar()">Facturar</button>'; }
function emite(){ fetch('/emitida').then(() => document.getElementById('fin').innerHTML = '<h1>Factura generada</h1>'); }
function facturar(){ location.search.includes('tarde') ? reto(emite) : emite(); }
function paso(){ location.search.includes('tarde') ? lista() : reto(lista); }
</script></body></html>""" % {"a": ""}
PERFIL = {"rfc": "XAXX010101000", "nombre": "PRUEBA PRUEBA", "cp": "01000", "regimen": "616", "correo": "a@b.mx", "uso_cfdi": "G03"}
TICKET = {"comercio": "Café", "folio": "123456", "total": 249, "fecha": "2026-12-29"}


@pytest.fixture
def portal():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            H.visto.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"reto" if "hcaptcha" in self.path else PAGINA.encode())

        def log_message(self, *a):
            pass
    H.visto = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{srv.server_address[1]}/", emitidas=lambda: H.visto.count("/emitida"),
                          entradas=lambda: len([v for v in H.visto if v == "/" or v.startswith("/?")]))
    srv.shutdown()


@pytest.fixture(scope="module")
def remoto():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    r = _remoto_en_otro_disco(puerto)
    assert "Listening" in r.stdout.readline()
    time.sleep(0.3)
    yield puerto
    r.kill()


@pytest.fixture
def browserless(monkeypatch, remoto):
    monkeypatch.setenv("BROWSERLESS_TOKEN", "x")
    monkeypatch.setenv("BROWSERLESS_SEGUNDOS", "900")
    monkeypatch.setenv("BROWSERLESS_HOST", f"ws://127.0.0.1:{remoto}")


def persona(cambio, antes=None):
    """La persona que contesta: apunta en qué navegador le salió. Aquí nada más llena la respuesta."""
    def f(page, info):
        f.donde.append("browserless" if navegador.restante(page.context.browser) < 1e6 else "servidor")
        if antes and antes(page, f):
            return True
        page.evaluate("document.querySelector('textarea').value = 'x'.repeat(30)")
        page.wait_for_timeout(400)
        return True
    f.donde, f.marcas, f.cambio, f.hasta = [], [], cambio, float("inf")
    f.al_remoto = lambda: f.marcas.append(1)
    return f


def receta(url):
    return {"nombre": "x", "estado": "verificada", "pasos": [{"ir": url}, {"llenar": {"#folio": "{ticket.folio}"}},
            {"clic": "#seguir"}, {"esperar": 1},
                      {"esperar_js": {"codigo": "!!document.querySelector('#emitir')", "segundos": 20}}],
            "emitir": [{"clic": "#emitir"}, {"esperar": 1}, {"esperar_texto": "Factura generada"}]}


def corre(portal, f, tmp_path, monkeypatch, tarde=False):
    monkeypatch.setattr(motor, "verificar_antes_de_emitir", lambda *a: None)
    return motor.facturar(receta(portal.url + ("?tarde" if tarde else "")), TICKET, PERFIL, emitir=True, salida=tmp_path, vivo=f)


def test_la_persona_la_contesta_en_browserless(portal, browserless, tmp_path, monkeypatch):
    f = persona("si_sale")
    res = corre(portal, f, tmp_path, monkeypatch)
    assert res.estado == "emitido", (res.mensaje, res.bitacora)
    assert f.donde == ["browserless"] and f.marcas and portal.emitidas() == 1 and portal.entradas() == 2


def test_si_ya_se_sabia_abre_alla_desde_el_principio(portal, browserless, tmp_path, monkeypatch):
    f = persona("ya")
    assert corre(portal, f, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["browserless"] and portal.entradas() == 1


def test_sin_browserless_todo_sigue_igual(portal, tmp_path, monkeypatch):
    f = persona(None)
    assert corre(portal, f, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["servidor"] and portal.entradas() == 1 and not f.marcas


def test_despues_de_facturar_ya_no_se_cambia(portal, browserless, tmp_path, monkeypatch):
    f = persona("si_sale")
    res = corre(portal, f, tmp_path, monkeypatch, tarde=True)
    assert res.estado == "emitido" and f.donde == ["servidor"]
    assert portal.emitidas() == 1 and portal.entradas() == 1


def test_si_browserless_se_corta_termina_en_el_servidor(portal, browserless, tmp_path, monkeypatch):
    def corta(page, f):
        if f.donde[-1] == "browserless":
            page.context.browser.close()
            return True
    f = persona("si_sale", antes=corta)
    assert corre(portal, f, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["browserless", "servidor"] and portal.emitidas() == 1


def test_si_se_corta_a_media_espera_no_se_toma_por_rechazo_del_portal(portal, browserless, tmp_path, monkeypatch):
    """La espera del portal se come el «Target closed» y acababa en «el portal no terminó de cargar» → ticket rechazado."""
    original = motor._js_seguro
    f = persona("si_sale")

    def js(page, codigo):
        if navegador.restante(page.context.browser) < 1e6:
            page.context.browser.close()
            raise motor.PortalError("el portal no terminó de cargar")
        return original(page, codigo)
    monkeypatch.setattr(motor, "_js_seguro", js)
    assert corre(portal, f, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["browserless", "servidor"] and portal.emitidas() == 1


def test_sin_tiempo_para_emitir_no_emite_alla(portal, browserless, tmp_path, monkeypatch):
    monkeypatch.setattr(navegador, "reserva", lambda: 10_000)
    monkeypatch.setattr(navegador, "MINIMO_PARA_CONTESTAR", -1e9)
    f = persona("si_sale")
    assert corre(portal, f, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["browserless", "servidor"] and portal.emitidas() == 1


def test_plan_gratis(portal, browserless, tmp_path, monkeypatch):
    monkeypatch.delenv("BROWSERLESS_SEGUNDOS")          # sesiones de 2 minutos
    f = persona("si_sale")
    assert corre(portal, f, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["browserless"] and portal.emitidas() == 1


def test_si_no_alcanza_a_contestar_le_sale_en_el_servidor(portal, browserless, tmp_path, monkeypatch):
    monkeypatch.delenv("BROWSERLESS_SEGUNDOS")
    monkeypatch.setattr(navegador, "reserva", lambda: 110)          # 10 s para llegar y contestar
    monkeypatch.setattr(navegador, "MINIMO_PARA_CONTESTAR", 1)
    f = persona("si_sale")

    def lenta(page, info):
        if navegador.restante(page.context.browser) < 1e6:
            f.donde.append("browserless")
            time.sleep(max(0, lenta.hasta - time.time()) + 0.1)      # se le fue el tiempo
            return False
        return f(page, info)
    lenta.cambio, lenta.hasta, lenta.al_remoto = "si_sale", float("inf"), lambda: None
    assert corre(portal, lenta, tmp_path, monkeypatch).estado == "emitido"
    assert f.donde == ["browserless", "servidor"] and portal.emitidas() == 1


def test_emitiendo_alla_nunca_vuelve_a_empezar(portal, browserless, tmp_path, monkeypatch):
    """La verificación sale después de «Facturar» y se acaba el tiempo: a revisión, jamás otra vuelta (serían 2 facturas)."""
    def lenta(page, info):
        lenta.hasta = time.time() - 1
        return False
    lenta.cambio, lenta.hasta, lenta.al_remoto = "ya", float("inf"), lambda: None
    res = corre(portal, lenta, tmp_path, monkeypatch, tarde=True)
    assert res.estado == "requiere_usuario" and res.fase == "emitir" and portal.entradas() == 1


def test_el_agente_tambien_cambia_y_no_empieza_a_ciegas(portal, browserless, tmp_path, monkeypatch):
    monkeypatch.setattr(motor, "verificar_antes_de_emitir", lambda *a: None)
    llenar, seguir = ("llenar", {"ref": "e0", "valor": "{ticket.folio}"}), ("clic", {"ref": "e1"})
    emitir = ("antes_de_emitir", {"ref": "e2", "resumen": "listo", "nombre_comercio": "Café"})
    guion = [llenar, seguir, llenar, seguir, emitir, ("terminar", {"estado": "listo", "mensaje": "factura generada"})]
    vistos = []

    class Falso:
        def create(self, **kw):
            vistos.append(json.dumps(kw["messages"][0]["content"], ensure_ascii=False, default=str))
            n, a = guion.pop(0)
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id="t", name=n, input=a)], usage=None)
    cliente = Falso()
    cliente.messages = cliente
    f = persona("si_sale")
    res, rec, _ = agente.facturar_con_agente(cliente, {**TICKET, "portal": portal.url}, PERFIL, emitir=False, autorizar=lambda: True,
                                             salida=tmp_path, log=lambda m: None, vivo=f)
    assert res.estado == "emitido", (res.mensaje, res.bitacora)
    assert f.donde == ["browserless"] and portal.emitidas() == 1
    assert "otro navegador" not in vistos[0] and "otro navegador" in vistos[2] and "ticket.folio" in vistos[2]


def test_solo_con_plan_que_alcance(monkeypatch):
    monkeypatch.delenv("BROWSERLESS_SEGUNDOS", raising=False)
    monkeypatch.setenv("BROWSERLESS_TOKEN", "x")
    # Gratis, sesiones de 2 minutos: con receta completa sí; con la IA no alcanza
    assert navegador.cambio_listo() and not navegador.cambio_listo(con_ia=True) and navegador.reserva() == 36
    monkeypatch.setenv("BROWSERLESS_SEGUNDOS", "900")
    assert navegador.cambio_listo(con_ia=True) and navegador.reserva() == 90
    monkeypatch.delenv("BROWSERLESS_TOKEN")
    assert not navegador.cambio_listo()


def test_los_bloqueos_del_portal_no_cambian_de_navegador(monkeypatch):
    from facturador import vivo
    monkeypatch.setattr(vivo, "detectar", lambda page: {"tipo": "pagina", "caja": {}, "botones": []})
    f = persona("si_sale", antes=lambda page, f: True)
    page = SimpleNamespace(context=SimpleNamespace(browser=object()), wait_for_timeout=lambda ms: None)
    motor.revisar_vivo(page, {"_vivo": f, "_cambiar_navegador": True})
    assert f.donde == ["servidor"]


def test_cuando_aplica_el_cambio(monkeypatch):
    from backend import worker
    escrito = []
    conn = SimpleNamespace(execute=lambda q, a=None: escrito.append((" ".join(q.split()), a)))
    monkeypatch.setattr(worker, "a_quien_avisar", lambda conn, t: ([], False))

    def cambio(datos=None, presente=True, listo=True):
        monkeypatch.setattr(worker, "usuario_presente", lambda t: presente)
        monkeypatch.setattr(navegador, "cambio_listo", lambda: listo)
        return worker.vivo_factory(conn, None, {"id": "t", "user_id": "u", "datos": datos or {}})
    assert cambio().cambio == "si_sale"
    assert cambio({"vivo": {"estado": "pendiente"}}).cambio == "ya"
    assert cambio(presente=False).cambio is None        # nadie la va a contestar: no se gasta una sesión
    assert cambio(listo=False).cambio is None
    assert cambio({"browserless": {"n": 3}}).cambio is None
    f = cambio({"browserless": {"n": 1}})
    f.al_remoto()
    f.al_remoto()
    marcas = [e for e in escrito if "browserless" in e[0]]
    assert len(marcas) == 1 and marcas[0][1] == (2, "t") and "tomado_hasta" in marcas[0][0]
