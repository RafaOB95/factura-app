"""
Carga el catálogo de comercios (facturador/comercios.yaml) en la tabla `comercios`.
Se puede correr las veces que sea: actualiza lo que ya existe.

    DATABASE_URL=postgres://... python -m backend.sembrar_comercios
"""

import json
import os
import re
import unicodedata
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
    "six_flags": {"tipo": "mes"},      # "el último día natural del mes en curso" (lo dice el portal)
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


def sincronizar(conn) -> int:
    """Lleva a la base lo que un arreglo corrigió en comercios.yaml para comercios que YA existían: RFC, alias,
    variables, dominio y plazo. Antes solo se daban de alta los nuevos, así que el doctor decía «aplicado» y el bot
    seguía con los datos viejos (Starbucks sin `marca` entró a la página de Domino's, 30/dic/2026).
    Solo suma: no quita RFC ni alias puestos a mano y no toca receta, modo ni activo."""
    datos = yaml.safe_load((RAIZ / "facturador" / "comercios.yaml").read_text(encoding="utf-8"))
    n = 0
    for clave, c in datos.items():
        plazo = c.get("plazo") or PLAZOS.get(clave)
        v = {"clave": clave, "rfcs": [r.upper() for r in c.get("rfc", [])], "alias": list(c.get("alias", [])),
             "variables": json.dumps(c.get("variables") or {}), "dominio": c.get("dominio"),
             "plazo": json.dumps(plazo) if plazo else None}
        n += conn.execute(
            """update comercios set
                 rfcs = (select coalesce(array_agg(distinct x), '{}')
                           from unnest(coalesce(rfcs, '{}') || %(rfcs)s::text[]) x),
                 alias = (select coalesce(array_agg(distinct x), '{}')
                            from unnest(coalesce(alias, '{}') || %(alias)s::text[]) x),
                 variables = coalesce(variables, '{}'::jsonb) || %(variables)s::jsonb,
                 dominio = coalesce(dominio, %(dominio)s::text),
                 plazo = coalesce(plazo, %(plazo)s::jsonb)
               where clave = %(clave)s and (
                 not coalesce(rfcs, '{}') @> %(rfcs)s::text[] or not coalesce(alias, '{}') @> %(alias)s::text[]
                 or not coalesce(variables, '{}'::jsonb) @> %(variables)s::jsonb
                 or (dominio is null and %(dominio)s::text is not null)
                 or (plazo is null and %(plazo)s::jsonb is not null))""", v).rowcount
    return n


# Plataformas que facturan para MUCHOS comercios con el mismo sitio: ahí el dominio no identifica al comercio
# (solo el RFC). Se usan para no juntar dos negocios distintos.
PLATAFORMAS_COMPARTIDAS = ("parrot.rest", "arkios.tax", "interfactura.com", "emite.mx", "cfdinova.com.mx",
                           "facturasdeprisa.com", "efectifactura.com", "edicomgroup.com")
_SOCIEDAD = re.compile(r"\b(s\.?\s?a\.?\s?p?\.?\s?i?\.?\s?(de)?\s?c\.?\s?v\.?|s\.?\s?de\s?r\.?\s?l\.?(\s?de\s?c\.?\s?v\.?)?"
                       r"|s\.?\s?c\.?)(?=\s|$)")


def limpiar_nombre(s: str | None) -> str:
    """«McDONALD'S, S.A. de C.V.» → «mcdonalds»: sin acentos, mayúsculas, apóstrofes ni razón social.
    Las demás puntuaciones quedan como espacio para comparar palabras completas."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"['’`´]", "", s)
    s = _SOCIEDAD.sub(" ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def es_compartido(dominio: str | None) -> bool:
    d = (dominio or "").lower()
    return any(d == p or d.endswith("." + p) or p in d for p in PLATAFORMAS_COMPARTIDAS)


def _mismo_dominio(a: str | None, b: str | None) -> bool:
    a, b = (a or "").lower().strip("."), (b or "").lower().strip(".")
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def mismo_comercio(a: dict, b: dict) -> bool:
    """Mismo negocio si comparten RFC, o el mismo portal propio (no una plataforma compartida)."""
    ra, rb = set(a.get("rfcs") or []), set(b.get("rfcs") or [])
    if ra and rb:
        return bool(ra & rb)   # ambos con RFC: manda el RFC (franquicias distintas tienen RFC distinto)
    # Plataforma compartida con el MISMO subdominio y un nombre/alias en común (Starbucks en alsea.interfactura.com,
    # 29/dic/2026: el registro del agente «alsea_interfactura_com» sin RFC nunca se juntaba con «alsea» y el ticket
    # se quedaba sin receta).
    da, db = (a.get("dominio") or "").lower().strip("."), (b.get("dominio") or "").lower().strip(".")
    if da and da == db:
        na = {limpiar_nombre(x) for x in [a.get("nombre"), *(a.get("alias") or [])]} - {""}
        nb = {limpiar_nombre(x) for x in [b.get("nombre"), *(b.get("alias") or [])]} - {""}
        if na & nb:
            return True
    return (_mismo_dominio(a.get("dominio"), b.get("dominio"))
            and not es_compartido(a.get("dominio")) and not es_compartido(b.get("dominio")))


def duplicados(comercios: list[dict]) -> list[tuple[str, str]]:
    """(clave sobrante, clave que se queda) para comercios activos que son el mismo negocio.
    Se queda el que tiene receta escrita; el sobrante es el que dio de alta el agente o la sonda con otro nombre
    (p. ej. «McDonald's» del agente y «mcdonalds» del doctor, 20/dic/2026)."""
    activos = [c for c in comercios if c.get("activo")]
    buenos = [c for c in activos if c.get("receta")]
    pares = []
    for c in activos:
        if c.get("receta"):
            continue
        for b in buenos:
            if b["clave"] != c["clave"] and mismo_comercio(c, b):
                pares.append((c["clave"], b["clave"]))
                break
    return pares


def dudosos(comercios: list[dict]) -> list[tuple[str, str]]:
    """Parejas con el mismo nombre limpio que NO se juntan solas (distinto RFC o portal): las revisa una persona."""
    activos = [c for c in comercios if c.get("activo") and limpiar_nombre(c.get("nombre"))]
    vistos, salida = {}, []
    for c in activos:
        n = limpiar_nombre(c["nombre"]).replace(" ", "")
        if n in vistos and not mismo_comercio(vistos[n], c):
            salida.append((vistos[n]["clave"], c["clave"]))
        vistos.setdefault(n, c)
    return salida


def _filas(conn) -> list[dict]:
    cols = ("clave", "nombre", "rfcs", "receta", "dominio", "activo", "alias")
    filas = conn.execute(f"select {', '.join(cols)} from comercios").fetchall()
    return [f if isinstance(f, dict) else dict(zip(cols, f)) for f in filas]


def unificar(conn) -> list[tuple[str, str]]:
    """Junta en un solo comercio los registros duplicados del mismo negocio: los tickets pasan al que tiene
    receta escrita, se le suman los alias y RFC del otro, y el sobrante se desactiva (no se borra)."""
    pares = duplicados(_filas(conn))
    for viejo, nuevo in pares:
        conn.execute("update tickets set comercio_clave = %s where comercio_clave = %s", (nuevo, viejo))
        conn.execute("update comercios set activo = false where clave = %s", (viejo,))
        conn.execute("""update comercios n set
                          alias = (select array_agg(distinct a) from unnest(n.alias || v.alias) a),
                          rfcs = (select array_agg(distinct r) from unnest(coalesce(n.rfcs, '{}') || coalesce(v.rfcs, '{}')) r),
                          dominio = coalesce(n.dominio, v.dominio)
                        from comercios v where n.clave = %s and v.clave = %s""", (nuevo, viejo))
    return pares


if __name__ == "__main__":
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        print(f"{sembrar(conn)} comercios cargados")
