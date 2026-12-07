"""
Ruteo: dado un ticket leído (por ticket_reader.py), decide qué receta usar y la ejecuta.

Uso:
    python -m facturador.ruteo ticket.json perfil.json            # simulación
    python -m facturador.ruteo ticket.json perfil.json --emitir   # emite de verdad
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

from .motor import Resultado, cargar_receta, facturar

AQUI = Path(__file__).parent


def cargar_comercios() -> dict:
    return yaml.safe_load((AQUI / "comercios.yaml").read_text(encoding="utf-8"))


def elegir(ticket: dict, comercios: dict) -> tuple[str, dict] | None:
    rfc = (ticket.get("rfc_emisor") or "").upper().replace("-", "").replace(" ", "")
    for clave, c in comercios.items():
        if rfc and rfc in [r.upper() for r in c.get("rfc", [])]:
            return clave, c
    # Respaldo: por nombre del comercio; gana el alias más largo ("oxxo gas" antes que "oxxo")
    nombre = " " + re.sub(r"[^a-z0-9áéíóúñ' ]", " ", (ticket.get("comercio") or "").lower()) + " "
    mejor = None
    for clave, c in comercios.items():
        for alias in c.get("alias", []):
            if f" {alias} " in nombre or (len(alias) > 4 and alias in nombre):
                if not mejor or len(alias) > mejor[0]:
                    mejor = (len(alias), clave, c)
    return (mejor[1], mejor[2]) if mejor else None


def procesar(ticket: dict, perfil: dict, emitir: bool = False, salida: Path = Path("facturas")) -> Resultado:
    eleccion = elegir(ticket, cargar_comercios())
    if not eleccion:
        return Resultado(estado="manual", receta="-", mensaje="comercio sin receta: va a la cola manual")
    clave, c = eleccion

    if c["modo"] != "auto" or "receta" not in c:
        return Resultado(estado=c["modo"], receta=c.get("receta", "-"),
                         mensaje=f"{clave}: {c.get('nota', 'sin receta automática')}")

    receta = cargar_receta(AQUI / "recetas" / f"{c['receta']}.yaml")
    carpeta = salida / clave
    return facturar(receta, ticket, perfil, emitir=emitir, salida=carpeta,
                    variables=c.get("variables", {}))


def main() -> None:
    p = argparse.ArgumentParser(description="Solicita la factura de un ticket en el portal del comercio")
    p.add_argument("ticket", help="JSON del ticket (salida de ticket_reader.py)")
    p.add_argument("perfil", help="JSON con los datos fiscales del receptor")
    p.add_argument("--emitir", action="store_true", help="emitir de verdad (no se puede deshacer)")
    p.add_argument("--salida", default="facturas")
    a = p.parse_args()

    ticket = json.loads(Path(a.ticket).read_text(encoding="utf-8"))
    perfil = json.loads(Path(a.perfil).read_text(encoding="utf-8"))
    if a.emitir:
        print(f"Vas a EMITIR una factura de {ticket.get('comercio')} por ${ticket.get('total')} "
              f"a nombre de {perfil.get('rfc')}. No se puede cancelar. Escribe 'si' para continuar: ", end="")
        if input().strip().lower() != "si":
            sys.exit("Cancelado.")

    r = procesar(ticket, perfil, emitir=a.emitir, salida=Path(a.salida))
    print(json.dumps(r.__dict__, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
