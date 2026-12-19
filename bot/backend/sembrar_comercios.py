"""
Carga el catálogo de comercios (facturador/comercios.yaml) en la tabla `comercios`.
Se puede correr las veces que sea: actualiza lo que ya existe.

    DATABASE_URL=postgres://... python -m backend.sembrar_comercios
"""

import json
import os
from pathlib import Path

import psycopg
import yaml

RAIZ = Path(__file__).resolve().parents[1]

# Plazos observados en los portales (revisión del 8 al 16 de noviembre de 2026)
PLAZOS = {
    "centro_santa_fe": {"tipo": "mes", "n": 2},
    "cinemex": {"tipo": "dias", "n": 30},
    "walmart": {"tipo": "dias", "n": 365},
    "alsea": {"tipo": "dias", "n": 30},
    "toks": {"tipo": "mes"},           # "durante el mes de consumo" (impreso en el ticket)
    "farmacias_del_ahorro": {"tipo": "dias", "n": 30},
    "benavides": {"tipo": "dias", "n": 30},
    "san_pablo": {"tipo": "dias", "n": 30},
    "costco": {"tipo": "anio"},
    "chedraui": {"tipo": "mes", "n": 10},
    "sanborns": {"tipo": "dias", "n": 7},
    "gasolineras_shell_mobil_pemex_bp": {"tipo": "dias", "n": 3},
}

NOMBRES = {
    "alsea": "Alsea (Starbucks, Vips, Domino's, Burger King, Chili's…)",
    "gasolineras_shell_mobil_pemex_bp": "Gasolineras (portal por estación)",
}


def sembrar(conn) -> int:
    datos = yaml.safe_load((RAIZ / "facturador" / "comercios.yaml").read_text(encoding="utf-8"))
    with conn.cursor() as cur:
        for clave, c in datos.items():
            cur.execute(
                """insert into comercios (clave, nombre, rfcs, alias, receta, modo, variables, plazo, nota)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   on conflict (clave) do update set
                     nombre = excluded.nombre, rfcs = excluded.rfcs, alias = excluded.alias,
                     receta = excluded.receta, modo = excluded.modo, variables = excluded.variables,
                     plazo = excluded.plazo, nota = excluded.nota""",
                (clave, NOMBRES.get(clave, clave.replace("_", " ").title()),
                 [r.upper() for r in c.get("rfc", [])], c.get("alias", []), c.get("receta"),
                 c.get("modo", "manual"), json.dumps(c.get("variables", {})),
                 json.dumps(PLAZOS[clave]) if clave in PLAZOS else None, c.get("nota")))
    return len(datos)


def agregar_nuevos(conn) -> int:
    """Da de alta los comercios del catálogo que aún no existen y le pone su receta a los que existían sin ella.
    Así una receta nueva que llega por un PR (p. ej. del doctor) funciona sin tocar la base a mano."""
    datos = yaml.safe_load((RAIZ / "facturador" / "comercios.yaml").read_text(encoding="utf-8"))
    n = 0
    for clave, c in datos.items():
        r = conn.execute(
            """insert into comercios (clave, nombre, rfcs, alias, receta, modo, variables, plazo, nota, dominio)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (clave) do update set
                 -- Un comercio que ya existía sin receta (lo dio de alta la sonda o el agente) recibe la que llegó
                 -- por un PR; lo demás que ya tenga en la base no se toca
                 receta = coalesce(comercios.receta, excluded.receta),
                 modo = case when comercios.receta is null and excluded.receta is not null
                             and comercios.modo <> 'manual' then excluded.modo else comercios.modo end,
                 rfcs = case when coalesce(cardinality(comercios.rfcs), 0) = 0 then excluded.rfcs else comercios.rfcs end,
                 dominio = coalesce(comercios.dominio, excluded.dominio)
               where comercios.receta is null and excluded.receta is not null""",
            (clave, c.get("nombre") or NOMBRES.get(clave, clave.replace("_", " ").title()),
             [r.upper() for r in c.get("rfc", [])], c.get("alias", []), c.get("receta"),
             c.get("modo", "manual"), json.dumps(c.get("variables", {})),
             json.dumps(c.get("plazo") or PLAZOS.get(clave)) if (c.get("plazo") or clave in PLAZOS) else None,
             c.get("nota"), c.get("dominio")))
        n += r.rowcount
    return n


if __name__ == "__main__":
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        print(f"{sembrar(conn)} comercios cargados")
