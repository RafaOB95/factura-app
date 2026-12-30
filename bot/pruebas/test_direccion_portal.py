"""30/dic/2026 (Six Flags): el bot entró a «webportal01.edicomgroup.com», no abrió y se rindió, aunque ya usaba
«webportal.edicomgroup.com» con otros comercios de la misma plataforma."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from facturador import agente, motor
from facturador.ruteo import cargar_comercios, elegir

MALA = "https://webportal01.edicomgroup.com/customers/sixflags/search.htm"
BUENA = "https://webportal.edicomgroup.com/customers/sixflags/search.htm"


def test_primero_el_servidor_que_ya_conocemos():
    assert agente.direcciones_parecidas(MALA)[0] == BUENA
    assert agente.direcciones_parecidas("https://webporta101.edicomgroup.com/customers/sixflags/search.htm")[0] == BUENA


def test_quita_digitos_que_sobran_en_uno_desconocido():
    assert "https://facturas.tienda.com.mx/x?a=1" in agente.direcciones_parecidas("https://facturas01.tienda.com.mx/x?a=1")
    assert "https://cdn.tienda.mx/" in agente.direcciones_parecidas("https://0cdn.tienda.mx/")


@pytest.mark.parametrize("url", [MALA, "https://facturas01.tienda.com.mx/x", "https://www3.costco.com.mx/facturacion"])
def test_nunca_sale_del_dominio_del_comercio(url):
    """Ahí se escriben los datos fiscales: no se prueba un dominio distinto al del ticket."""
    base = agente._dominio_base(agente.urlsplit(url).hostname)
    otras = agente.direcciones_parecidas(url)
    assert all(agente.urlsplit(o).hostname.endswith("." + base) for o in otras) and url not in otras


@pytest.mark.parametrize("url", [None, "", "https://tienda.com.mx/x", "http://127.0.0.1:80/x"])
def test_sin_nada_que_corregir(url):
    assert agente.direcciones_parecidas(url) == []


def _agente(monkeypatch, tmp_path, abren):
    """Corre el agente con un navegador real pero sin red: `abren` dice qué direcciones responden."""
    visto = {}
    monkeypatch.setattr(agente, "url_responde", lambda page, url, espera=60: url in abren)
    monkeypatch.setattr(agente.Agente, "_paso", lambda self, page, paso, res, fase: visto.setdefault("pasos", []).append(paso))

    def correr(self, page, *, fase, url_inicial, res):
        visto.update(url=url_inicial, portal=self.ticket.get("portal"))
        return "incompleta", "hasta aquí"
    monkeypatch.setattr(agente.Agente, "correr", correr)
    res, _, _ = agente.facturar_con_agente(None, {"comercio": "Six Flags", "portal": MALA, "total": 1}, {}, emitir=False,
                                           salida=tmp_path, log=lambda m: None)
    return res, visto


def test_el_agente_sigue_con_la_buena(monkeypatch, tmp_path):
    res, visto = _agente(monkeypatch, tmp_path, {BUENA})
    assert visto["url"] == visto["portal"] == BUENA and visto["pasos"] == [{"ir": BUENA}]
    assert res.datos["portal_corregido"] == BUENA and any("no abre" in b for b in res.bitacora)


def test_si_la_del_ticket_abre_no_se_cambia(monkeypatch, tmp_path):
    res, visto = _agente(monkeypatch, tmp_path, {MALA, BUENA})
    assert visto["url"] == MALA and "portal_corregido" not in res.datos


def test_six_flags_tiene_receta_con_la_direccion_buena():
    _, c = elegir({"rfc_emisor": "VSC8609016J2", "comercio": "Six Flags México"}, cargar_comercios())
    r = motor.cargar_receta(Path(motor.__file__).parent / "recetas" / f"{c['receta']}.yaml")
    assert motor.resolver(r["pasos"][0]["ir"], r["variables"]) == BUENA
    llenar = next(p["llenar"] for p in r["pasos"] if "llenar" in p)
    ctx = {"ticket": {"folio": "160335115965 20261228214545", "fecha": "2026-12-28"}}
    assert [motor.resolver(v, ctx) for v in llenar.values()] == ["16033511596520261228214545", "2026-12-28"]


class Pagina:
    """Navegador de mentira: {dirección: texto}; lo que no está, no existe."""
    def __init__(self, sitios, inicial=""):
        self.sitios, self.actual, self.visitas = sitios, inicial, []

    def goto(self, url, **k):
        self.visitas.append(url)
        if url not in self.sitios:
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")
        self.actual = self.sitios[url]
        return type("R", (), {"status": 200})()

    def title(self):
        return ""

    def inner_text(self, _):
        return self.actual


@pytest.fixture(autouse=True)
def sin_esperas(monkeypatch):
    monkeypatch.setattr(agente, "_texto_cargado", lambda page, segundos=4: page.inner_text("body"))


CAFE = {"comercio": "Café Lunita", "rfc_emisor": "CLU010101AB1"}
FORMA = "Facturación electrónica. Número de ticket, RFC"


@pytest.mark.parametrize("leida,buena", [
    ("https://facturaci0n.cafelunita.com.mx/ticket", "https://facturacion.cafelunita.com.mx/ticket"),    # 0 por o
    ("https://porta1.cafelunita.com.mx/cfdi", "https://portal.cafelunita.com.mx/cfdi"),                  # 1 por l
    ("https://cafelunita.com.mx/factura", "https://www.cafelunita.com.mx/factura"),                       # faltó www
    ("https://www.cafelunita.com.mx/facturacion/indx.php", "https://www.cafelunita.com.mx/facturacion/"),  # mal el final
    ("https://www.cafelunita.com.mx/fact", "https://facturacion.cafelunita.com.mx/"),                      # otro subdominio
])
def test_encuentra_la_buena_aunque_no_la_conozca(leida, buena):
    assert agente.corregir_direccion(Pagina({buena: FORMA}), leida, CAFE, lambda m: None) == buena


def test_prefiere_la_de_facturacion_a_la_portada():
    p = Pagina({"https://www.cafelunita.com.mx/": "Bienvenidos", "https://facturacion.cafelunita.com.mx/": FORMA})
    assert agente.corregir_direccion(p, "https://www.cafelunita.com.mx/fact", CAFE, lambda m: None) == \
        "https://facturacion.cafelunita.com.mx/"
    p = Pagina({"https://www.cafelunita.com.mx/": "Bienvenidos"})     # solo hay portada: se busca desde ahí
    assert agente.corregir_direccion(p, "https://www.cafelunita.com.mx/fact", CAFE, lambda m: None) == \
        "https://www.cafelunita.com.mx/"


def test_otro_dominio_solo_si_nombra_al_comercio():
    otra = "https://www.cafelunita.com.mx/facturacion"
    leida = "https://www.cafe1unita.com.mx/facturacion"
    assert agente.corregir_direccion(Pagina({otra: "Café Lunita · " + FORMA}), leida, CAFE, lambda m: None) == otra
    assert agente.corregir_direccion(Pagina({otra: "Emisor CLU010101AB1. " + FORMA}), leida, CAFE, lambda m: None) == otra
    assert agente.corregir_direccion(Pagina({otra: "Sistema de otra empresa. " + FORMA}), leida, CAFE, lambda m: None) is None


def test_paginas_que_no_sirven_y_limite():
    p = Pagina({"https://facturas.cafelunita.com.mx/": "404 Página no encontrada. Facturación"})
    assert agente.corregir_direccion(p, "https://www.cafelunita.com.mx/fact", CAFE, lambda m: None) is None
    assert len(p.visitas) <= agente.MAX_DIRECCIONES


def test_si_el_portal_bloquea_no_se_busca_por_donde_entrar():
    p = Pagina({"https://facturacion.cafelunita.com.mx/": FORMA}, inicial="Web Page Blocked. Attack ID: 20000051")
    assert agente.corregir_direccion(p, "https://www.cafelunita.com.mx/fact", CAFE, lambda m: None) is None
    assert not p.visitas


def test_se_leyo_mal_todo_y_la_cadena_conocida_gana_a_la_portada():
    buena = "https://facturacion.cafelunita.com/x"
    assert buena in agente.direcciones_probables("https://facturaci0n.cafe1unita.com/x")
    p = Pagina({"https://www.soriana.com/facturacion": FORMA, "https://www.soriiana.com.mx/": "Bienvenidos"})
    assert agente.corregir_direccion(p, "https://www.soriiana.com.mx/fact", {"comercio": "Soriana"}, lambda m: None) == \
        "https://www.soriana.com/facturacion"


def test_primero_se_relee_en_la_foto():
    """Lo impreso en el ticket manda sobre cualquier combinación nuestra."""
    p = Pagina({"https://ticket.lunitacafe.mx/": FORMA, "https://facturacion.cafelunita.com.mx/": FORMA})
    pedidas = []

    def releer(antes):
        pedidas.append(antes)
        return ["https://ticket.lunitacafe.mx/"]
    leida = "https://www.cafelunita.com.mx/fact"
    assert agente.corregir_direccion(p, leida, CAFE, lambda m: None, releer) == "https://ticket.lunitacafe.mx/"
    assert pedidas == [leida] and p.visitas == ["https://ticket.lunitacafe.mx/"]


def test_las_combinaciones_salen_de_lo_que_dice_la_foto():
    p = Pagina({"https://facturacion.lunitacafe.mx/": FORMA})
    assert agente.corregir_direccion(p, "https://www.cafelunita.com.mx/fact", CAFE, lambda m: None,
                                     lambda antes: ["https://www.lunitacafe.mx/fact"]) == "https://facturacion.lunitacafe.mx/"


def test_si_la_foto_falla_se_sigue_sin_ella():
    def releer(antes):
        raise RuntimeError("usage limit")
    p = Pagina({"https://facturacion.cafelunita.com.mx/": FORMA})
    assert agente.corregir_direccion(p, "https://www.cafelunita.com.mx/fact", CAFE, lambda m: None, releer) == \
        "https://facturacion.cafelunita.com.mx/"


def test_relectura_de_la_direccion(monkeypatch):
    from facturador import cliente_pro, lector_ia
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cliente_pro, "_binario", lambda: "claude")
    pedido = {}

    def correr(cmd, input, **k):
        pedido.update(texto=input, esquema=json.loads(cmd[cmd.index("--json-schema") + 1]))
        return SimpleNamespace(stdout=json.dumps({"structured_output": {
            "portal": "WebPortal.edicomgroup.com/customers/ sixflags/search.htm", "portal_2": ""}}))
    foto = b"\xff\xd8\xff\xe0foto"
    assert lector_ia.releer_direccion(foto, MALA, correr) == ["https://WebPortal.edicomgroup.com/customers/sixflags/search.htm"]
    assert set(pedido["esquema"]["properties"]) == {"portal", "portal_2"}
    assert MALA in pedido["texto"] and "letra por letra" in pedido["texto"] and "dígito por dígito" not in pedido["texto"]
