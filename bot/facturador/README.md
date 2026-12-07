# Facturador: motor de recetas

Pide facturas en los portales de los comercios **sin usar IA**. Un solo motor ejecuta
recetas YAML; cada receta describe un proveedor de portal y sirve para todos los
comercios que lo usan.

```
ticket_reader.py  →  ruteo.py (RFC/nombre → receta)  →  motor.py (Playwright)  →  PDF + XML
```

## Instalación

```bash
pip install playwright pyyaml
playwright install chromium
```

## Uso

```bash
# Simulación (por defecto): llena todo, verifica que el portal reconozca el ticket y se detiene
python -m facturador.ruteo ticket.json perfil.json

# Emitir de verdad (pide confirmación; una factura emitida no se puede cancelar)
python -m facturador.ruteo ticket.json perfil.json --emitir
```

`perfil.json`: `{"rfc", "nombre", "cp", "regimen", "uso_cfdi", "correo"}`

## Estados que devuelve

| Estado | Qué significa | Qué hace la app |
| --- | --- | --- |
| `simulado` | Todo cuadra, listo para emitir | Pedir confirmación al usuario |
| `emitido` | Factura generada y descargada | Guardar en la bóveda |
| `requiere_usuario` | Apareció un CAPTCHA | Flujo asistido en el celular |
| `rechazado` | El portal no reconoce el ticket o los datos | Avisar al usuario con el mensaje del portal |
| `incompleta` | Falta un dato o la receta no conoce el paso | Cola manual; completar la receta |
| `asistido` / `manual` | El comercio no tiene receta automática | Flujo asistido o cola manual |

Si algo falla, el motor guarda una captura de pantalla del portal.

## Recetas

| Receta | Comercios | Estado |
| --- | --- | --- |
| `solucion_factible` | Centro Santa Fe (y otros clientes del proveedor) | Verificada |
| `edicom` | Cinemex | Verificada (reCAPTCHA invisible) |
| `interfactura` | 10 marcas de Alsea: Starbucks, Vips, Domino's, Burger King, Chili's… | Borrador |
| `walmart` | Walmart, Bodega Aurrera | Borrador |
| `masfacturaweb_v2` | Farmacias del Ahorro | Borrador |
| `edx_retail` | Benavides | Borrador |
| `pegaso` | San Pablo | Borrador |
| `costco`, `liverpool`, `office_depot`, `oxxo` | Cada uno | Borrador |

Un **borrador** llena el primer formulario y se detiene en el paso `pendiente`; nunca emite.
Para completarlo hace falta un ticket real de ese comercio: se recorre el portal una vez,
se escriben los pasos que faltan y se cambia `estado: verificada`.

## Acciones disponibles en una receta

`ir`, `llenar`, `seleccionar`, `marcar`, `clic`, `esperar`, `esperar_texto`,
`error_si_texto`, `verificar_texto`, `leer`, `captcha`, `descargar`, `pendiente`.
Los valores usan plantillas con filtros: `{ticket.folio|sin_diagonal}`, `{ticket.total|monto2}`,
`{ticket.fecha|fecha_dmy}`.

Selectores: `name=rfc`, `label=Uso CFDI`, `texto=Buscar`, `placeholder=RFC`, CSS o `xpath=...`.

## Pruebas

```bash
python -m facturador.pruebas.test_motor
```

Corren contra un portal simulado local (copia del flujo de Solución Factible), no contra el real.
