"""
Monitoreo de recetas: corre cada receta automática en SIMULACIÓN (nunca emite) con un ticket de
prueba y avisa cuáles dejaron de funcionar (el portal cambió, bloquea la IP del servidor, etc.).

Tickets de prueba: un JSON por comercio en facturador/monitoreo/tickets/<clave>.json, con el mismo
formato que produce el lector (folio, total, fecha, rfc_emisor, ...). Sirve un ticket real ya
facturado: el portal dirá "ya facturado" y eso también prueba que el portal responde.

Uso (en el servidor, por ejemplo con cron una vez al día):

    python -m facturador.monitoreo perfil.json
    python -m facturador.monitoreo perfil.json --comercio san_pablo

Sale con código 1 si alguna receta falló. Guarda un reporte en monitoreo/reportes/AAAA-MM-DD.json
y capturas de pantalla de los fallos.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from .motor import cargar_receta, facturar
from .ruteo import AQUI, cargar_comercios

TICKETS = AQUI / "monitoreo" / "tickets"
REPORTES = AQUI / "monitoreo" / "reportes"

# Un rechazo con este texto significa que el portal respondió y reconoció el ticket
# (ya estaba facturado): la receta funciona.
YA_FACTURADO = re.compile(r"factura(d[oa]|ción previa)|ya (fue|se) factur", re.I)


def clasificar(estado: str, mensaje: str) -> str:
    """ok | usuario | falla"""
    if estado == "simulado":
        return "ok"
    if estado == "rechazado" and YA_FACTURADO.search(mensaje or ""):
        return "ok"
    if estado == "requiere_usuario":
        return "usuario"   # CAPTCHA: no es una falla de la receta
    return "falla"


def revisar(clave: str, c: dict, perfil: dict, salida: Path) -> dict:
    receta_nombre = c.get("receta")
    base = {"comercio": clave, "receta": receta_nombre}
    ruta_receta = AQUI / "recetas" / f"{receta_nombre}.yaml"
    receta = cargar_receta(ruta_receta)
    if receta.get("estado") == "borrador":
        return {**base, "resultado": "omitido", "mensaje": "receta en borrador"}
    ruta_ticket = TICKETS / f"{clave}.json"
    if not ruta_ticket.exists():
        return {**base, "resultado": "omitido", "mensaje": f"falta ticket de prueba ({ruta_ticket.name})"}

    ticket = json.loads(ruta_ticket.read_text(encoding="utf-8"))
    r = facturar(receta, ticket, perfil, emitir=False, salida=salida / clave,
                 variables=c.get("variables", {}))
    return {**base, "resultado": clasificar(r.estado, r.mensaje), "estado": r.estado,
            "mensaje": r.mensaje, "captura": r.captura}


def main() -> None:
    p = argparse.ArgumentParser(description="Prueba en simulación las recetas automáticas")
    p.add_argument("perfil", help="JSON con los datos fiscales del receptor")
    p.add_argument("--comercio", help="solo este comercio (clave de comercios.yaml)")
    a = p.parse_args()

    perfil = json.loads(Path(a.perfil).read_text(encoding="utf-8"))
    hoy = datetime.now().strftime("%Y-%m-%d")
    salida = REPORTES / hoy
    salida.mkdir(parents=True, exist_ok=True)

    resultados = []
    for clave, c in cargar_comercios().items():
        if a.comercio and clave != a.comercio:
            continue
        if c.get("modo") != "auto" or "receta" not in c:
            continue
        try:
            resultados.append(revisar(clave, c, perfil, salida))
        except Exception as e:   # un comercio roto no debe tumbar el monitoreo de los demás
            resultados.append({"comercio": clave, "receta": c.get("receta"), "resultado": "falla",
                               "mensaje": f"{type(e).__name__}: {str(e)[:200]}"})

    (REPORTES / f"{hoy}.json").write_text(json.dumps(resultados, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    for r in resultados:
        print(f"[{r['resultado'].upper():8}] {r['comercio']:24} {r.get('mensaje', '')[:90]}")
    fallas = [r for r in resultados if r["resultado"] == "falla"]
    print(f"\n{len(resultados)} revisados, {len(fallas)} con falla")
    sys.exit(1 if fallas else 0)


if __name__ == "__main__":
    main()
