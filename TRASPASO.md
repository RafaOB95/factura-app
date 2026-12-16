# Traspaso del proyecto Factura

Documento para que cualquier persona o asistente de IA (Claude, ChatGPT/Codex, un programador) pueda retomar el
proyecto sin el historial de chats. **Quien haga cambios importantes, que actualice este archivo.**

Última actualización: 16/dic/2026.

## Qué es

SaaS para México: el usuario toma una foto de un ticket de compra y la app genera la factura (CFDI 4.0, XML + PDF)
en el portal del comercio, sola. Hoy es un piloto con un usuario real (la familia del dueño). La meta es venderlo a
independientes (régimen 612 / RESICO).

## Cómo está armado

| Pieza | Dónde | Qué hace |
|---|---|---|
| App web / PWA | raíz del repo (`index.html`, `app.js`, `estilos.css`, `sw.js`), publicada en GitHub Pages desde `main` | Subir fotos, ver tickets y facturas, perfiles fiscales (varios RFC), avisos |
| App nativa | `movil/` (Capacitor 9) | Android: APK que arma GitHub Actions (`.github/workflows/android.yml`, release `android-prueba`). iPhone: se instala desde Xcode con cuenta gratuita (caduca cada 7 días, sin notificaciones). Las apps nativas traen una **copia** de la página: los cambios de la web solo llegan reinstalando |
| Base de datos | Supabase (proyecto `cfvpgyxloxdrdsgpgqnn`) | Tablas `tickets`, `facturas`, `perfiles_fiscales`, `comercios`, `eventos` (historial de estados), `diagnosticos`, `doctor_sesiones`, `uso_ia` (costo de IA por ticket), `push_suscripciones`. Fotos y archivos en Storage (bucket `tickets`) |
| Bot | `bot/` en un servidor AWS Lightsail (`/opt/factura`, servicio `factura-bot`, variables en `/etc/factura.env`). **Se actualiza solo desde `main` cada 5 min** | Lee el ticket (OCR + IA), elige el comercio y su receta, llena el portal con Playwright, emite y guarda XML/PDF |

### El bot por dentro

- `bot/backend/worker.py`: toma tickets de la cola (3 en paralelo), decide qué hacer y cambia estados. Leer
  `terminar()`, `terminar_simulado()`, `marcar_ya_facturado()`.
- `bot/facturador/motor.py`: ejecuta las **recetas** (YAML en `bot/facturador/recetas/`). Acciones: `ir`, `llenar`,
  `escribir`, `clic`, `seleccionar`, `esperar_texto`, `error_si_texto`, `exigir_js`, `si_texto`, `opcional`,
  `descargar`, `descargar_auto`, `captcha_usuario`, etc. Filtros de valores (`|monto2`, `|hora_compra`, ...).
- `bot/facturador/comercios.yaml`: catálogo de comercios (RFC, alias, dominio, receta, variables). Se siembra en la
  tabla `comercios`.
- `bot/facturador/agente.py`: agente de IA que navega portales nuevos sin receta.
- `bot/backend/doctor.py`: cuando un ticket falla, Claude en el servidor intenta arreglar la receta y abre un PR.
- `bot/backend/revision.py`: además, cada ticket que falla dispara una tarea de Claude Code en la nube
  ("Arreglar tickets fallidos de Factura") que investiga, arregla con prueba y mezcla si pasan las pruebas
  (salvo rutas delicadas, ver abajo).
- `bot/backend/avisos.py`: notificaciones (Web Push y Android vía Firebase FCM, proyecto `factura-19038`).
- Pruebas: `cd bot && python -m pytest pruebas -q` (≈100 pruebas). **Todo arreglo lleva su prueba.**

### Estados de un ticket

`subido → leido → en_cola → procesando → (listo | por_emitir) → facturado`. Desvíos: `requiere_usuario` (pide código o
dato al usuario), `error` (se reintenta solo), `manual` (lo revisa el doctor / la tarea), `rechazado` (el portal dijo
que no, p. ej. ya facturado o fuera de plazo), `vencido`.

## Reglas acordadas (no romperlas)

1. **Todo automático.** El usuario solo escribe códigos de CAPTCHA o datos que el portal pide. Con el perfil en
   «facturar sin confirmar» un ticket **nunca** debe quedarse esperando el botón «Facturar».
2. **Nunca resolver ni saltarse CAPTCHAs** ni protecciones anti-robots. Se le piden al usuario.
3. **No duplicar facturas.** Si algo falla después de dar clic en emitir y no es seguro que no salió, no se
   reintenta a ciegas.
4. **El cliente no ve detalles internos** («ajustando el portal», selectores, recetas). Ver `mensajeCliente()` en
   `app.js` y `mensaje_cliente()` en `worker.py`.
5. **Merges a `main` con aprobación del dueño.** La tarea automática puede mezclar sola arreglos con pruebas que no
   toquen rutas delicadas: `bot/backend/doctor.py`, `bot/servidor/`, `bot/backend/sql/`, `.github/`.
6. **Nada de llaves ni contraseñas en el código ni en chats.** Viven en el servidor (`/etc/factura.env`,
   `/etc/factura-fcm.json`); se cargan con los scripts de `bot/servidor/activar-*.sh`, que el dueño corre.
7. **No mencionar a los clientes que se usa IA de un proveedor en particular.**
8. Este repo es **público**: no subir datos personales (RFC, correos, tickets reales) más allá de lo indispensable.

## Estado (16/dic/2026)

- 23 tickets subidos de ~15 comercios. Todos los que tenían portal se facturaron; solo ~10 % salió a la primera
  (el resto pasó por algún arreglo). La reparación automática ya arregla un portal nuevo en ~10 min.
- Costo estimado de IA a precios de API: ~US$1 por ticket en promedio; casi todo es aprender portales nuevos
  (una vez por comercio). Leer un ticket cuesta ~US$0.06. Hoy corre con el plan de Claude del dueño.
- 8 tickets facturados no tienen XML/PDF en la app (el portal los mandó solo por correo o falló la descarga).

## Pendientes

### Del dueño
- Crear el Gmail del buzón de facturas y su contraseña de aplicación (se carga en el servidor con un script).
- Android: instalar el APK nuevo y activar avisos.
- Seguridad: borrar archivos `.json` de claves descargados; rotar la clave de Firebase y el token de la tarea
  automática (se expusieron parcialmente).
- Renovar la app de iPhone en Xcode cada 7 días (próxima: 21/dic).

### Del bot (por prioridad)
1. **Comercios sin portal**: detectar «facturas por WhatsApp / por correo / en sucursal» o tickets sin RFC; no
   mandarlos al agente; en la app mostrar qué hacer (botón de WhatsApp con mensaje prellenado). Hay 3 tickets así.
2. Pantalla del ticket: quitar `[object Object]` (campo `escaner`) y evitar preguntas con listas enormes o etiquetas
   sin sentido (pasó con Wansoft: 1,984 opciones, etiqueta «example»).
3. Si el ticket no trae la dirección del portal, **buscarla en internet** (así se resolvió Estacionamientos Santa
   Teresa → Best Parking → portal Pegaso).
4. El doctor no debe pedir códigos al usuario mientras investiga; solo uno al facturar de verdad.
5. Avisar al subir la foto si el ticket salió cortado.
6. Tablero con el % de tickets que salen a la primera, por semana.
7. Buzón de facturas (Gmail, IMAP): ligar cada XML/PDF a su ticket por RFC receptor + RFC emisor + total + fecha
   (UUID para duplicados), reenviar al cliente; y solicitud automática por correo a comercios que facturan así.

### Para vender
Cuenta de Apple Developer; aviso de privacidad, términos y cobro; pasar del plan de Claude a la API; dominio propio;
WhatsApp Business Platform (oficial) si hay suficientes comercios que facturan por WhatsApp.

## Cómo trabajar si hay varias IAs o personas

- Repartir áreas para no tocar los mismos archivos a la vez (p. ej. una la app, otra las recetas).
- Todo por rama + PR con descripción clara; el dueño aprueba.
- Antes de empezar: `git pull`, leer este archivo y los PR recientes.
