"""
Cliente para el agente usando Claude Code (`claude -p`) con la suscripción del dueño (Pro/Max).

Solo para uso personal durante el piloto. Para atender a clientes se debe usar una API key
(ANTHROPIC_API_KEY): las reglas de Anthropic no permiten servir a terceros con credenciales de suscripción.

Imita lo mínimo de anthropic.Anthropic().messages.create(...) que usa el agente:
recibe la conversación y devuelve un objeto con .content = [bloque tool_use].
La conversación vive en una sesión de Claude Code (--resume), así cada turno solo manda lo nuevo.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

ESQUEMA = {
    "type": "object",
    "properties": {
        "herramienta": {"type": "string"},
        "entrada": {"type": "object"},
    },
    "required": ["herramienta", "entrada"],
}


def _binario() -> str:
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")


def _texto_de(contenido, guardar=None) -> str:
    """Convierte el último mensaje del agente (texto o resultados de herramientas) en texto plano.
    guardar(png) -> ruta: las capturas de pantalla se dejan en un archivo que Claude abre con Read."""
    if isinstance(contenido, str):
        return contenido
    partes = []
    for b in contenido:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            c = b.get("content")
            if isinstance(c, list):
                # Hasta el 30/dic/2026 aquí se contestaba «captura no disponible»: el agente navegaba a ciegas
                img = next((x for x in c if isinstance(x, dict) and x.get("type") == "image"), None)
                ruta = guardar(base64.b64decode(img["source"]["data"])) if img and guardar else None
                c = (f"La captura de la página está en {ruta}. Ábrela con Read y después responde con la siguiente "
                     "herramienta." if ruta else "(captura no disponible; usa el texto de la página)")
            partes.append(f"Resultado:\n{c}")
        elif isinstance(b, dict) and b.get("type") == "text":
            partes.append(b["text"])
        elif isinstance(b, str):
            partes.append(b)
    return "\n\n".join(partes)


class ClienteClaudeCode:
    def __init__(self, modelo: str | None = None, correr=subprocess.run, timeout: int = 180):
        self.modelo = modelo or os.environ.get("AGENTE_MODELO_PRO", "sonnet")
        self.correr, self.timeout = correr, timeout
        self.sesion: str | None = None
        self.n = 0
        self.messages = self
        self._tmp = tempfile.TemporaryDirectory(prefix="factura-pantalla-")   # se borra con el cliente
        self._capturas = 0

    def _guardar(self, png: bytes) -> str:
        self._capturas += 1
        ruta = Path(self._tmp.name) / f"pantalla_{self._capturas}.png"
        ruta.write_bytes(png)
        return str(ruta)

    def create(self, *, system, tools, messages, **_):
        sistema = system[0]["text"] if isinstance(system, list) else system
        herramientas = "\n".join(f"- {t['name']}: {t['description']} Entrada: {json.dumps(t['input_schema']['properties'], ensure_ascii=False)}"
                                 for t in tools)
        prompt = _texto_de(messages[-1]["content"], self._guardar)
        if self.sesion is None:
            prompt = ("HERRAMIENTAS DISPONIBLES (responde SIEMPRE con una sola: herramienta + entrada):\n"
                      + herramientas + "\n\n" + prompt)
        cmd = [_binario(), "-p", "--output-format", "json", "--json-schema", json.dumps(ESQUEMA),
               "--model", self.modelo, "--permission-mode", "dontAsk", "--disallowedTools",
               "Bash,Edit,Write,Glob,Grep,WebFetch,WebSearch,Agent,NotebookEdit",
               # Read solo dentro de la carpeta de capturas: el texto del portal es de terceros
               "--allowedTools", f"Read(/{self._tmp.name}/**)", "--add-dir", self._tmp.name,
               "--system-prompt", sistema]
        if self.sesion:
            cmd += ["--resume", self.sesion]
        r = self.correr(cmd, input=prompt, capture_output=True, text=True, timeout=self.timeout,
                        env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
        try:
            salida = json.loads(r.stdout)
        except (json.JSONDecodeError, TypeError):
            raise RuntimeError(f"claude -p no respondió JSON: {(r.stdout or r.stderr or '')[:300]}")
        from . import uso_ia
        uso_ia.de_claude_code("agente", self.modelo, salida)
        if salida.get("is_error"):
            raise RuntimeError(f"claude -p falló: {str(salida.get('result'))[:300]}")
        self.sesion = salida.get("session_id") or self.sesion
        acc = salida.get("structured_output")
        if not acc:
            try:
                acc = json.loads(salida.get("result") or "")
            except json.JSONDecodeError:
                acc = {"herramienta": "esperar", "entrada": {"segundos": 1}}
        self.n += 1
        bloque = SimpleNamespace(type="tool_use", id=f"pro{self.n}", name=acc["herramienta"], input=acc.get("entrada") or {})
        return SimpleNamespace(content=[bloque])
