"""
Prueba a pedido: ¿sirve Browserless con un captcha de verdad? (idea del dueño, 31/dic/2026, con Chedraui)

Toma un ticket que YA está facturado, abre su portal en Browserless, llena los datos y le muestra el código de seguridad a
la persona en la app. Con lo que ella escriba se sabe si el portal lo acepta. No puede salir otra factura: solo corre con
tickets que ya tienen la suya y nunca llega al bloque `emitir`. El ticket no cambia de estado ni entra a la fila.

Se pide escribiendo en app_config:  browserless_captcha = {"ticket": "<id>", "pedida": "<fecha ISO>"}
El bot la ve en menos de un minuto, la corre una vez y deja ahí mismo el resultado.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import tempfile
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from facturador import motor, navegador

CLAVE = "browserless_captcha"
CADUCA = 10 * 60          # una petición vieja no se corre: la persona ya no está viendo la app
PARA_TERMINAR = 35        # lo que tarda el portal en contestar después del código (Chedraui: ~30 s)


def _ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _guardar(conn, valor: dict) -> None:
    conn.execute("""insert into app_config (clave, valor) values (%s, %s)
                    on conflict (clave) do update set valor = excluded.valor""",
                 (CLAVE, json.dumps(valor, ensure_ascii=False)))


def pedida(conn) -> dict | None:
    """La petición pendiente, si hay una reciente que nadie ha corrido."""
    fila = conn.execute("select valor from app_config where clave = %s", (CLAVE,)).fetchone()
    v = json.loads(fila["valor"]) if fila else {}
    if not v.get("ticket") or v.get("empezo"):
        return None
    hace = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(v["pedida"])
    return v if hace.total_seconds() < CADUCA else None


def correr(conn, almacen, v: dict, recetas: Path, headless: bool = True) -> dict:
    from . import worker
    t = conn.execute("select * from tickets where id = %s", (v["ticket"],)).fetchone()
    if not t or t["estado"] != "facturado" or not conn.execute(
            "select 1 from facturas where ticket_id = %s", (t["id"],)).fetchone():
        return {"ok": False, "motivo": "solo se prueba con un ticket que ya tiene su factura"}
    c = conn.execute("select * from comercios where clave = %s", (t["comercio_clave"],)).fetchone()
    perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone()
    receta = motor.cargar_receta(recetas / f"{c['receta']}.yaml")
    inicio, r = time.time(), {"ok": False, "comercio": c["clave"], "codigo_mostrado": False, "codigo_escrito": False}

    def en_vivo(page, info) -> bool:      # solo para saber cuánto le queda a la sesión (motor: navegador.poner_limite)
        return False
    en_vivo.hasta = float("inf")

    def pedir(png, *a, **k):
        r["codigo_mostrado"], r["segundos_en_mostrarlo"] = True, round(time.time() - inicio)
        queda = en_vivo.hasta + navegador.reserva() - time.time() - PARA_TERMINAR
        # La persona ya avisó que está en la app: cuenta como presente
        f = worker.pedir_captcha_factory(conn, almacen, {**t, "usuario_presente": dt.datetime.now(dt.timezone.utc)},
                                         espera_max=int(max(20, min(180, queda))))
        codigo = f(png, *a, **k)
        r["codigo_escrito"] = r["codigo_escrito"] or bool(codigo)
        return codigo

    try:
        with tempfile.TemporaryDirectory() as tmp:
            res = motor._facturar(receta, dict(t["datos"]), worker.perfil_para_portal(perfil, t), emitir=False, salida=Path(tmp),
                                  headless=headless, variables=c["variables"], pedir_captcha=pedir, vivo=en_vivo, remoto=True)
        # «Ya está facturado» o quedar listo para emitir: en los dos casos el portal aceptó el código
        r |= {"estado": res.estado, "mensaje": navegador.sin_llave(res.mensaje)[:300], "pasos": len(res.bitacora),
              "ok": r["codigo_escrito"] and (res.estado == "simulado" or bool(res.datos.get("rechazo_portal")) or
                                             "facturad" in (res.mensaje or "").lower()),
              "pagina": (res.datos.get("texto_pagina") or "")[:400]}
    except motor.SesionAgotada as e:
        r |= {"estado": "sin_tiempo", "mensaje": f"la sesión de Browserless se acabó ({e})"}
    finally:
        # El ticket queda tal como estaba
        conn.execute("""update tickets set mensaje = %s, falta_codigo = false, captcha_pedido = null, captcha_path = null
                        where id = %s""", (t["mensaje"], t["id"]))
    r["en_browserless"], r["segundos"] = math.isfinite(en_vivo.hasta), round(time.time() - inicio)
    r["ok"] = r["ok"] and r["en_browserless"]
    return r


def proceso() -> None:
    """Corre la petición en un proceso aparte, para no detener al bot."""
    from .almacen import desde_entorno
    from .worker import RECETAS
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
        v = pedida(conn)
        if not v:
            return
        v["empezo"] = _ahora()
        _guardar(conn, v)          # primero: así nunca se corre dos veces
        try:
            v["resultado"] = correr(conn, desde_entorno(), v, RECETAS)
        except Exception as e:
            v["resultado"] = {"ok": False, "error": f"{type(e).__name__}: {navegador.sin_llave(e)[:300]}"}
        v["termino"] = _ahora()
        _guardar(conn, v)
        print(f"[browserless] prueba con captcha: {json.dumps(v['resultado'], ensure_ascii=False)[:300]}", flush=True)


def hay_una() -> bool:
    if not navegador.disponible():
        return False
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
            return bool(pedida(conn))
    except Exception as e:
        print(f"[browserless] {type(e).__name__}: {str(e)[:200]}", flush=True)
        return False
