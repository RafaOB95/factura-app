"""30/dic/2026 (Corsa): la factura llegó a las 8:21 pero la emite «Park Auto», con otro RFC que el del ticket. Había dos
tickets de $60, el bot no supo de cuál era y el correo no se volvía a mirar."""
import datetime as dt
import json
from email.message import EmailMessage

import pytest

from backend import correo, worker

RFC = "XAXX010101000"
CORSA = {"id": 1, "total": 60, "rfc_emisor": "AAA010101AAA", "pedida_a": "corsa.com.mx", "dominio": "corsa.com.mx"}
OTRO = {"id": 2, "total": 60, "rfc_emisor": "BBB010101BBB", "dominio": "otro.mx"}
F = {"receptor": RFC, "emisor": "PPP010101PPP", "total": 60.0, "xml": True, "de": "Facturas <facturas.park@corsa.com.mx>"}


def test_desempata_quien_manda_el_correo_o_los_rfc_del_catalogo():
    assert correo.elegir_ticket(F, [CORSA, OTRO], RFC)["id"] == 1
    assert correo.elegir_ticket({**F, "de": "x@nadie.mx"}, [CORSA, OTRO], RFC) is None
    assert correo.elegir_ticket({**F, "de": "x@nadie.mx"}, [{**CORSA, "rfcs": ["PPP010101PPP"]}, OTRO], RFC)["id"] == 1
    assert correo.elegir_ticket(F, [CORSA, {**CORSA, "id": 3}], RFC) is None        # dos del mismo comercio: no se adivina


@pytest.mark.parametrize("de,t,si", [
    ("a@fact.corsa.com.mx", CORSA, True), ("a@nocorsa.com.mx", CORSA, False), ("", CORSA, False), (None, {}, False),
    ("tienda@gmail.com", {"pedida_a": "tienda@gmail.com"}, True), ("b@gmail.com", {"pedida_a": "tienda@gmail.com"}, False)])
def test_lo_manda_el_comercio(de, t, si):
    assert correo.lo_manda_el_comercio(de, t) is si


def test_al_repasar_no_basta_el_total():
    f = {**F, "repaso": True}
    assert correo.elegir_ticket(f, [OTRO], RFC) is None and correo.elegir_ticket(f, [CORSA], RFC)["id"] == 1
    assert correo.elegir_ticket({**f, "de": "x@y.mx", "emisor": "BBB010101BB8"}, [OTRO], RFC)["id"] == 2   # una letra mal leída


class Base:
    """Lo mínimo de la base para `revisar`: app_config, un perfil y los tickets sin factura."""
    def __init__(self, tickets, **cfg):
        self.cfg, self.tickets, self.ligados = {k: json.dumps(v) for k, v in cfg.items()}, tickets, []

    def execute(self, sql, p=()):
        self.r = []
        if "from perfiles_fiscales" in sql:
            self.r = [{"id": 9, "user_id": 9, "rfc": RFC, "correo": "c@x.mx"}]
        elif sql.startswith("select valor from app_config"):
            clave = sql.split("'")[1]
            self.r = [{"valor": self.cfg[clave]}] if clave in self.cfg else []
        elif "insert into app_config" in sql:
            self.cfg[sql.split("('")[1].split("'")[0]] = p[0]
        elif "left join comercios" in sql:
            self.r = [{**t, "user_id": 9} for t in self.tickets if t["id"] not in self.ligados]
        elif sql.startswith("update tickets"):
            self.ligados.append(p[-1])
        return self

    def fetchone(self):
        return self.r[0] if self.r else None

    def fetchall(self):
        return self.r


@pytest.fixture
def buzon(monkeypatch):
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"] = F["de"], "FACTURAS", "<1@corsa>"
    m.set_content("x")

    class IMAP:
        bajados = 0

        def __init__(self, *a): pass
        def login(self, *a): pass
        def select(self, *a, **k): pass
        def logout(self): pass
        def list(self): return "OK", []

        def uid(self, que, *a):
            if que == "search":
                return "OK", [b"1"]
            if "HEADER" in a[-1]:
                return "OK", [(b"1", b"Message-ID: <1@corsa>\r\n")]
            IMAP.bajados += 1
            return "OK", [(b"1", m.as_bytes())]
    monkeypatch.setenv("CORREO_USUARIO", "b@gmail.com")
    monkeypatch.setenv("CORREO_CLAVE", "x")
    monkeypatch.setattr(correo.imaplib, "IMAP4_SSL", IMAP)
    monkeypatch.setattr(correo, "adjuntos", lambda msg: [("f.xml", b"x")])
    monkeypatch.setattr(correo, "datos_factura", lambda a: {**{k: v for k, v in F.items() if k != "de"}, "uuid": "ABCDEF12"})
    monkeypatch.setattr(correo, "atender_respuestas", lambda *a, **k: None)
    return IMAP


class Almacen:
    def subir(self, ruta, *a):
        return ruta


def test_repasa_una_vez_lo_que_ya_habia_visto_sin_ligar(buzon):
    c = Base([CORSA, OTRO], correo_vistos=["<1@corsa>"])
    assert correo.revisar(c, Almacen(), log=lambda m: None) == 1 and c.ligados == [1]
    assert json.loads(c.cfg["correo_sin_ligar"]) == {}
    assert correo.revisar(c, Almacen(), log=lambda m: None) == 0 and buzon.bajados == 1      # no se vuelve a bajar


def test_sin_ticket_se_reintenta_cada_seis_horas(buzon, monkeypatch):
    c = Base([], correo_vistos=[], correo_sin_ligar={})
    leer = lambda: correo.revisar(c, Almacen(), log=lambda m: None)
    assert leer() == 0 and leer() == 0 and buzon.bajados == 1
    c.tickets = [CORSA]
    ahora = correo.time.time()
    monkeypatch.setattr(correo.time, "time", lambda: ahora + 7 * 3600)
    assert leer() == 1 and c.ligados == [1]
    assert len(json.loads(c.cfg["correo_bitacora"])) == 2


def test_si_se_vence_se_reintenta_cada_cuatro_horas(monkeypatch):
    hoy, esperas = dt.date.today(), []
    monkeypatch.setattr(worker, "terminar", lambda *a, reintentar_en=None: esperas.append(reintentar_en) or "error")
    res = type("R", (), {"mensaje": "No encontrado"})()

    def prueba(vence, n, dias=2):
        t = {"id": 1, "fecha_compra": hoy - dt.timedelta(days=dias), "vence": hoy + dt.timedelta(days=vence),
             "datos": {"reintentos_recientes": n}}
        return worker.reintento_por_ticket_reciente(Base([]), t, "w", res, None)
    assert prueba(1, 1) and prueba(0, 5, dias=3) and esperas == [4 * 3600] * 2
    assert prueba(30, 1) and esperas[-1] == 24 * 3600
    assert prueba(1, 8) is None and prueba(30, 2) is None and prueba(1, 0, dias=3) is None and prueba(-1, 1, dias=3) is None


def test_reintentar_porque_el_comercio_no_lo_sube_no_gasta_intentos(monkeypatch):
    """La fila deja de tomar los tickets con 5 intentos: Six Flags se quedaba sin reintentos en su último día."""
    sql = []
    conn = type("C", (), {"execute": lambda self, q, p=(): sql.append(q)})()
    monkeypatch.setattr(worker, "terminar", lambda *a, **k: "error")
    hoy = dt.date.today()
    t = {"id": 1, "fecha_compra": hoy, "vence": hoy, "datos": {"reintentos_recientes": 4}}
    worker.reintento_por_ticket_reciente(conn, t, "w", type("R", (), {"mensaje": "No encontrado"})(), None)
    assert len(sql) == 1 and "intentos = greatest(intentos - 1, 0)" in sql[0]
