"""14/dic: con «facturar sin confirmar», un ticket que el portal reconoce NUNCA debe quedarse en «listo» esperando al
usuario (pasaba cuando lo terminaba el agente de IA en modo prueba: Walmart $12 y $1,054)."""
from backend import worker


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, q, args=None):
        self.sql.append(q)
        return self


def _correr(monkeypatch, perfil, emitiendo=False, datos=None):
    estados = []
    monkeypatch.setattr(worker, "terminar", lambda conn, t, w, estado, mensaje=None, *a, **k: estados.append(estado) or estado)
    conn = Conn()
    r = worker.terminar_simulado(conn, {"id": "x", "datos": datos or {}}, "w", perfil, emitiendo)
    return r, conn.sql


def test_sin_confirmar_se_autoriza_solo(monkeypatch):
    r, sql = _correr(monkeypatch, {"emitir_sin_confirmar": True})
    assert r == "por_emitir"
    assert any("autorizado_en = now()" in q for q in sql)


def test_si_pide_confirmar_se_queda_en_listo(monkeypatch):
    r, sql = _correr(monkeypatch, {"emitir_sin_confirmar": False})
    assert r == "listo" and not sql


def test_no_da_vueltas_sin_fin(monkeypatch):
    assert _correr(monkeypatch, {"emitir_sin_confirmar": True}, emitiendo=True)[0] == "listo"
