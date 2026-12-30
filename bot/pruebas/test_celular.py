"""17/dic: portales con firewall anti-bots (Autopista Chamapa, La Comer, Farmacias Guadalajara) se facturan desde el
celular del cliente. El guion se arma con los datos del ticket y la firma del firewall se reconoce sin falsos positivos."""
import pytest

from backend import worker
from facturador import celular, motor

TICKET = {"comercio": "Autopista La Venta - Chamapa", "plaza_de_cobro": "Interlomas", "carril": "27",
          "id_transito": "10045433", "folio": "3696152", "fecha": "2026-12-14", "hora": "18:56", "total": 57,
          "texto": "Plaza de cobro: Interlomas\nFecha: 14/12/2026 Hora: 18:56:40\nFoli0:3696152 ID Transito: 10045433"}
PERFIL = {"rfc": "XAXX010101000", "nombre": "PRUEBA", "cp": "01430", "regimen": "612", "correo": "a@b.mx",
          "uso_cfdi": "G03"}


def test_guion_chamapa_con_datos_del_ticket():
    g = celular.guion("chamapa", TICKET, PERFIL)
    v = {p.get("campo"): p.get("valor") for p in g["pasos"] if "valor" in p}
    assert g["portal"].startswith("https://www.facturacioncha-vta.com.mx")
    assert v["Entronque"] == "INTERLOMAS"            # del campo «plaza de cobro» que guarda el lector
    assert v["Carril"] == "27"
    assert v["ID Tránsito"] == "10045433"             # NO el folio
    assert v["Fecha-Hora"] == "14/12/2026 18:56:40"   # con segundos, del texto del ticket
    assert v["Cantidad pagada"] == "57"               # sin decimales
    assert v["Regimen fiscal"] == "612" and v["Uso de CFDI"] == "Gastos en general"
    assert g["pasos"][-1]["accion"] == "alto"          # el cliente da el último toque
    assert "Factura generada correctamente" in g["exito"]


def test_guion_falla_si_falta_un_dato():
    with pytest.raises(motor.RecetaIncompleta):
        celular.guion("chamapa", {**TICKET, "id_transito": None}, PERFIL)


@pytest.mark.parametrize("texto,titulo,status,cab,esperado", [
    ("The URL you requested has been blocked. Attack ID: 20000051", "Web Page Blocked!", 500, {}, "FortiWeb"),
    ("", "Attention Required! | Cloudflare", 403, {"server": "cloudflare", "cf-ray": "x"}, "Cloudflare"),
    ("Access Denied You don't have permission. Reference #18.1453d117", "Access Denied", 403,
     {"server": "AkamaiGHost"}, "Akamai"),
    ("", "", 403, {"set-cookie": "incap_ses_1024=abc"}, "Imperva"),
    ("The requested URL was rejected. Please consult with your administrator.\n\nYour support ID is 0000-0000",  # Edicom
     "Error Page", 403, {}, "F5"),
])
def test_reconoce_firewalls(texto, titulo, status, cab, esperado):
    assert celular.firma_antibot(texto, titulo, status, cab) == esperado


@pytest.mark.parametrize("texto,titulo,status,cab", [
    ("Facturación electrónica. Captura tu ticket", "Kiosco Facturación", 200, {}),
    ("Página no encontrada", "404", 404, {"server": "cloudflare"}),
    ("Su sesión expiró, acceso denegado", "Portal", 200, {}),
    ("", "", 403, {"server": "nginx"}),                  # 403 sin firma de firewall: no se asume bloqueo
    ("Facturación", "HEB", 200, {"set-cookie": "incap_ses_1=a"}),   # Imperva que sí deja pasar
])
def test_sin_falsos_positivos(texto, titulo, status, cab):
    assert celular.firma_antibot(texto, titulo, status, cab) is None


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, args=None):
        self.sql.append((q, args))
        return self


def test_pasar_a_celular_guarda_guion_y_pide_al_cliente(monkeypatch):
    estados = []
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, mensaje=None, *a, **k: estados.append((estado, mensaje)) or estado)
    monkeypatch.setattr(worker.avisos, "avisar_usuario", lambda *a, **k: 1)
    conn = Conn()
    c = {"clave": "autopista_chamapa", "nombre": "Autopista", "receta": "chamapa", "modo": "celular", "variables": {}}
    r = worker.pasar_a_celular(conn, {"id": "x", "user_id": "u", "datos": TICKET}, "w", c, PERFIL)
    assert r == "requiere_usuario"
    assert "celular" in estados[0][1]
    import json
    guardado = json.loads(conn.sql[0][1][0])["en_celular"]
    assert guardado["guion"]["pasos"] and guardado["portal"].startswith("https://")
    assert ["ID de tránsito", "10045433"] in guardado["copiar"]


def test_sin_guion_igual_pasa_al_celular_con_el_portal(monkeypatch):
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, *a, **k: estado)
    monkeypatch.setattr(worker.avisos, "avisar_usuario", lambda *a, **k: 1)
    conn = Conn()
    c = {"clave": "la_comer", "nombre": "La Comer", "receta": None, "variables": {}}
    r = worker.pasar_a_celular(conn, {"id": "x", "user_id": "u", "datos": {"comercio": "La Comer", "folio": "1"}},
                               "w", c, PERFIL, "Cloudflare", "https://www.lacomer.com.mx/emision-cfdiwebangular/")
    import json
    g = json.loads(conn.sql[0][1][0])["en_celular"]
    assert r == "requiere_usuario" and g["guion"] is None and g["firewall"] == "Cloudflare"
    assert g["portal"] == "https://www.lacomer.com.mx/emision-cfdiwebangular/"


def test_hcaptcha_cuenta_como_antibot():
    from facturador.celular import firma_antibot
    assert firma_antibot("Verifying that you are not a robot...", "arkios") == "hCaptcha"
