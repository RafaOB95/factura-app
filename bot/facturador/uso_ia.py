"""
Cuánto gasta cada ticket en IA (tokens y costo estimado a precios de la API de Anthropic).
Las llamadas se acumulan en memoria y el worker las guarda en la tabla `uso_ia` al terminar el ticket.
Con la suscripción (Claude Code) también se registran: el costo es el equivalente si se pagara por API.
"""
from __future__ import annotations

# USD por millón de tokens: entrada, salida, lectura de caché (platform.claude.com/docs/en/about-claude/pricing, dic 2026)
PRECIOS = {
    "opus": (4.00, 20.00, 0.20),
    "haiku": (0.10, 0.50, 0.01),
    "sonnet": (2.00, 10.00, 0.10),
}

_acumulado: list[dict] = []


def costo(modelo: str, entrada: int, salida: int, cache: int = 0) -> float:
    m = (modelo or "sonnet").lower()
    pe, ps, pc = next((p for k, p in PRECIOS.items() if k in m), PRECIOS["sonnet"])
    return round((entrada * pe + salida * ps + cache * pc) / 1_000_000, 6)


def registrar(tipo: str, modelo: str, entrada: int = 0, salida: int = 0, cache: int = 0,
              costo_usd: float | None = None) -> None:
    """tipo: lectura | agente | doctor. entrada = tokens de entrada sin caché (incluye escrituras de caché)."""
    _acumulado.append({"tipo": tipo, "modelo": modelo, "entrada": int(entrada or 0), "salida": int(salida or 0),
                       "cache": int(cache or 0),
                       "costo": costo_usd if costo_usd is not None else costo(modelo, entrada, salida, cache)})


def de_usage_api(tipo: str, modelo: str, u) -> None:
    """Desde el objeto `usage` de la API de Anthropic."""
    if u is None:
        return
    g = (lambda k: getattr(u, k, 0) or 0) if not isinstance(u, dict) else (lambda k: u.get(k) or 0)
    registrar(tipo, modelo, g("input_tokens") + g("cache_creation_input_tokens"), g("output_tokens"),
              g("cache_read_input_tokens"))


def de_claude_code(tipo: str, modelo: str, salida: dict) -> None:
    """Desde la respuesta JSON de `claude -p` (trae usage y total_cost_usd)."""
    u = salida.get("usage") or {}
    entrada = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
    registrar(tipo, modelo, entrada, u.get("output_tokens") or 0, u.get("cache_read_input_tokens") or 0,
              salida.get("total_cost_usd"))


def tomar() -> list[dict]:
    global _acumulado
    filas, _acumulado = _acumulado, []
    return filas
