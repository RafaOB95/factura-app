"""
Dónde se guardan fotos, facturas y capturas de error.

- Local: una carpeta (desarrollo y pruebas).
- Supabase Storage: buckets privados `tickets` y `facturas` (producción).
"""

from __future__ import annotations

import os
from pathlib import Path


class AlmacenLocal:
    def __init__(self, raiz: str | Path):
        self.raiz = Path(raiz)

    def subir(self, ruta: str, contenido: bytes, tipo: str = "application/octet-stream") -> str:
        destino = self.raiz / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(contenido)
        return ruta

    def bajar(self, ruta: str) -> bytes:
        return (self.raiz / ruta).read_bytes()

    def borrar(self, rutas: list[str]) -> None:
        for r in rutas:
            (self.raiz / r).unlink(missing_ok=True)


class AlmacenSupabase:
    """Usa la API REST de Storage con la service key (solo en el servidor, nunca en la app)."""

    def __init__(self, url: str | None = None, clave: str | None = None):
        import httpx
        self.url = (url or os.environ["SUPABASE_URL"]).rstrip("/") + "/storage/v1/object"
        clave = clave or os.environ["SUPABASE_SERVICE_ROLE_KEY"]
        self.http = httpx.Client(headers={"Authorization": f"Bearer {clave}", "apikey": clave}, timeout=60)

    def subir(self, ruta: str, contenido: bytes, tipo: str = "application/octet-stream") -> str:
        r = self.http.post(f"{self.url}/{ruta}", content=contenido,
                           headers={"Content-Type": tipo, "x-upsert": "true"})
        r.raise_for_status()
        return ruta

    def bajar(self, ruta: str) -> bytes:
        r = self.http.get(f"{self.url}/{ruta}")
        r.raise_for_status()
        return r.content

    def borrar(self, rutas: list[str]) -> None:
        """Borra de verdad (Storage), agrupando por bucket: la ruta empieza con el bucket (tickets/...)."""
        por_bucket: dict[str, list[str]] = {}
        for r in rutas:
            bucket, _, resto = r.partition("/")
            por_bucket.setdefault(bucket, []).append(resto)
        for bucket, nombres in por_bucket.items():
            for i in range(0, len(nombres), 100):
                r = self.http.request("DELETE", f"{self.url}/{bucket}", json={"prefixes": nombres[i:i + 100]})
                r.raise_for_status()


def desde_entorno():
    if os.environ.get("SUPABASE_URL"):
        return AlmacenSupabase()
    return AlmacenLocal(os.environ.get("ALMACEN_LOCAL", "almacen"))
