# Traspaso del proyecto Factura

Documento para que cualquier persona o asistente de IA (Claude, ChatGPT/Codex, un programador) pueda retomar el
proyecto sin el historial de chats. **Quien haga cambios importantes, que actualice este archivo.**

Última actualización: 30/dic/2026.

## Qué es

SaaS para México: el usuario toma una foto de un ticket de compra y la app genera la factura (CFDI 4.0, XML + PDF)
en el portal del comercio, sola. Hoy es un piloto con un usuario real (la familia del dueño). La meta es venderlo a
independientes (régimen 612 / RESICO).

## Cómo está armado

| Pieza | Dónde | Qué hace |
|---|---|---|
| App web / PWA | raíz del repo (`index.html`, `app.js`, `estilos.css`, `sw.js`), publicada en GitHub Pages desde `main` | Subir fotos, ver tickets y facturas, perfiles fiscales (varios RFC), avisos |
| App nativa | `movil/` (Capacitor 9) | Android: APK que arma GitHub Actions (`.github/workflows/android.yml`, release `android-prueba`). iPhone: se instala desde Xcode con cuenta gratuita (caduca cada 7 días, sin notificaciones). Las apps instaladas desde el 30/dic/2026 abren con la última versión publicada (`movil/arranque.js`) y, sin conexión, con la copia que traen; las anteriores solo cambian reinstalando. Lo que toca código nativo (`movil/ios`, `movil/android`, plugins) siempre pide reinstalar |
| Base de datos | Supabase (proyecto `cfvpgyxloxdrdsgpgqnn`) | Tablas `tickets`, `facturas`, `perfiles_fiscales`, `comercios`, `eventos` (historial de estados), `diagnosticos`, `doctor_sesiones`, `uso_ia` (costo de IA por ticket), `push_suscripciones`. Fotos y archivos en Storage (bucket `tickets`) |
| Bot | `bot/` en un servidor AWS Lightsail (`/opt/factura`, servicio `factura-bot`, variables en `/etc/factura.env`). **Se actualiza solo desde `main` cada 5 min** | Lee el ticket (OCR + IA), elige el comercio y su receta, llena el portal con Playwright, emite y guarda XML/PDF |

## Qué hace hoy la app, paso a paso

1. **El usuario sube la foto** (una o varias). Si son varias, la app pregunta si son partes del mismo ticket
   (se juntan) o tickets distintos (uno por foto). El ticket queda **en cola**; el servidor procesa 3 a la vez y los
   demás esperan su turno. Un ticket atorado no frena a los demás.
2. **Lectura.** Un OCR propio con reglas por comercio y, además, Claude leyendo la foto completa. Se cruzan los dos:
   en lo importante (comercio, total, fecha, portal, forma de pago) manda la IA; si no coinciden, los valores
   alternativos quedan como candidatos y el portal decide cuál es el bueno. Se sacan comercio, RFC del emisor,
   folio / código de facturación, total, fecha, forma de pago y la dirección del portal si viene impresa.
3. **Duplicados.** Si el ticket ya se había subido (mismo comercio, folio y total): si el original ya está facturado
   se avisa «ya está facturado»; si no, se juntan. Nunca se factura dos veces.
4. **¿De qué comercio es?** Se busca en el catálogo por RFC del emisor, por el dominio del portal impreso o por el
   nombre (alias).
5. **Facturar en el portal**, según el caso:
   - **Comercio con receta escrita** (YAML en `bot/facturador/recetas/`, p. ej. Walmart, Chedraui, Sanborns): el motor
     la sigue paso a paso.
   - **Comercio que ya se aprendió antes** (receta guardada por la IA en `comercios.receta_json`): se reutiliza.
   - **Comercio nuevo (primera vez)**: el **agente de IA** abre el portal (el impreso en el ticket o, si no abre, el
     conocido de la cadena), lo navega como una persona, llena los datos y **aprende la receta** para la próxima vez.
     No busca el portal en internet todavía (pendiente 3).
   - **Comercio marcado sin facturación automática** en el catálogo: queda en `manual`.
   - **Portal que rechaza al servidor** (firewall anti-bots o reCAPTCHA): el ticket pasa al **celular del cliente**, ver
     «Facturar desde el celular».
   - **Comercio que factura por correo**: el bot manda la solicitud con la foto (`worker.pedir_por_correo`) y la factura se
     guarda sola cuando llega. Si es por WhatsApp o en sucursal, el ticket queda `rechazado` y se le dice al cliente cómo.
6. **Antes de emitir** se verifica en pantalla que el RFC, el nombre y el total sean los correctos; si algo no cuadra,
   no se emite.
7. **Emitir.** Si el perfil está en «facturar sin confirmar» (lo normal), se emite solo; si no, el ticket queda en
   «Listo para facturar» hasta que el usuario toque «Facturar».
8. **Si el portal pide un CAPTCHA o un dato** que no tenemos, el ticket pasa a «Necesita tu ayuda» y la app (y el
   aviso al celular) le pide el código o el dato al usuario.
9. **Al terminar** se descargan el XML y el PDF, se guardan en la app (tabla `facturas` + Storage) y se avisa al
   usuario. Si la descarga falla, el ticket queda facturado y la factura le llega al cliente por correo desde el
   portal.
10. **Si algo falla:**
    - Falla de la receta antes de emitir → el agente intenta repararla en ese mismo momento.
    - Falla temporal del portal (lento, caído, «inténtelo más tarde») → se reintenta solo con esperas crecientes.
    - Si no se pudo → el **doctor** (en el servidor) y la **tarea automática de Claude Code** investigan, arreglan
      la receta con una prueba, la aplican y reintentan el ticket. El cliente solo ve «En proceso».
    - Si falló justo al emitir y no es seguro que la factura no salió → no se reintenta solo (para no duplicar).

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
- `bot/backend/revision.py`: **segundo nivel**. Si el doctor agotó sus 3 sesiones y el ticket sigue sin factura, el
  vigía (`worker.escalar_a_revision`) dispara la tarea de Claude Code en la nube ("Arreglar tickets fallidos de
  Factura"), que investiga, arregla con prueba y mezcla si pasan las pruebas (salvo rutas delicadas, ver abajo).
  Cómo salió la última llamada: `app_config` → `revision_estado`. Solo si a las 3 h sigue igual se avisa al operador.
- **XML faltante** (la factura se emitió pero la app solo tiene el PDF, o nada): el ticket se queda en «Facturado» y
  `worker.recuperar_xml` corre el bloque `recuperar:` de la receta cuando la cola está vacía (nunca `pasos` ni `emitir`).
  Si el XML llega por correo, `correo.completar_factura` lo agrega a la factura que ya existía.
- `sembrar_comercios.sincronizar`: al arrancar lleva a la base lo que cambió en `comercios.yaml` (RFC, alias,
  variables, dominio, plazo) también para comercios que ya existían.
- `bot/backend/avisos.py`: notificaciones (Web Push y Android vía Firebase FCM, proyecto `factura-19038`).
- Pruebas: `cd bot && python -m pytest pruebas -q` (~320 pruebas). **Todo arreglo lleva su prueba.**

### Facturar desde el celular

Hay portales que no dejan pasar al servidor. **No se les engaña** (regla 2): el portal se abre dentro de la app, en el
teléfono del cliente, y él da los toques que el portal vigila.

- `worker.pasar_a_celular` guarda en `datos.en_celular` el portal y los datos para copiar (`copiar:` en la receta pone los
  nombres que usa el portal). `worker.verificacion_al_celular` decide cuándo un captcha manda ahí.
- Si hay **guion** (`bot/facturador/celular/<receta>.yaml`), la app llena sola y se detiene en el botón final
  (`llenadorPortal` en `app.js`). `parcial: true` = solo se conocen las primeras pantallas. Hoy: Chamapa y Costco.
- Sin guion, la app instalada muestra una barra con los datos encima del portal (`barraPortal`).
- reCAPTCHA **invisible** (Costco): no hay nada que resolver, solo una calificación de la visita. El bot lo reintenta 4 veces
  espaciadas y siempre igual, con el botón del celular a la mano.

### Facturas que llegan por correo

`bot/backend/correo.py` revisa el buzón (Gmail) cada 5 min y liga cada XML/PDF a su ticket: RFC del cliente + total, y si hay
varios, RFC del emisor, RFC del catálogo o dominio de quien lo manda. Lo que no se pudo ligar se repasa cada 6 h.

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
5. **Publicación en `main`.** Un arreglo de Claude va en una rama `arreglo-claude/<tema>` con su prueba y su PR: GitHub
   corre las pruebas (`pruebas.yml`) y, si pasan, lo publica solo (`publicar-arreglos.yml`). Esperan al dueño los que
   tocan rutas delicadas (`bot/backend/doctor.py`, `bot/servidor/`, `bot/backend/sql/`, `.github/`) o borran pruebas,
   y cualquier rama con otro nombre.
6. **Nada de llaves ni contraseñas en el código ni en chats.** Viven en el servidor (`/etc/factura.env`,
   `/etc/factura-fcm.json`); se cargan con los scripts de `bot/servidor/activar-*.sh`, que el dueño corre.
7. **No mencionar a los clientes que se usa IA de un proveedor en particular.**
8. Este repo es **público**: no subir datos personales (RFC, correos, tickets reales) más allá de lo indispensable.

## Estado (cierre del 30/dic/2026)

- 68 tickets: 57 facturados, 3 esperando que el cliente los termine en su celular, 2 reintentándose, 2 pedidos al comercio,
  4 sin factura en línea o ya no facturables. 12 de los facturados no tienen XML en la app.
- 40 comercios activos: 29 automáticos, 4 asistidos (captcha que escribe la persona), 3 desde el celular, 4 manuales.
- Costo estimado de IA a precios de API (medido el 16/dic): ~US$1 por ticket en promedio; casi todo es aprender portales
  nuevos. Hoy corre con el plan de Claude del dueño.

### Revisión del 30/dic/2026

- 53 tickets: 47 facturados, 3 pedidos al comercio y en espera, 3 sin factura en línea. A la primera: 6 de 53.
  32 necesitaron que alguien los regresara a la fila por fuera del bot.
- Piezas que estaban rotas sin avisar y se arreglaron: `revision.pedir` (borrada el 18/dic en #113, el error quedaba en
  un `except: pass`), catálogo que no llegaba a la base, agente que exigía ver un total que el portal no enseña, agente
  sin capturas de pantalla con el plan, fallas de la receta tomadas por «el comercio aún no tiene tu ticket», envío de
  correos que se caía después del primero.
- **Regla nueva:** nada de `except: pass` en piezas automáticas; toda pieza deja su estado en `app_config`.
- Lo que se agregó ese día (#184 a #202), con su prueba cada uno: dirección del portal mal leída, portal que rechaza la
  verificación, ticket sin receta en modo celular, factura sin propina, factura ya generada que nunca se vuelve a emitir,
  factura por correo de otra razón social, reintentos cuando el ticket está por vencer, y Costco. El detalle está en cada PR.

## Browserless (navegador rentado)

`bot/facturador/navegador.py` decide de dónde sale el navegador. Sirve para abrir más navegadores a la vez sin crecer el
servidor; **no** es para entrar a portales que bloquean bots: va sin resolver captchas (lo pidió el dueño, 31/dic/2026), y sin
`stealth`, sin proxy residencial y sin los captchas invisibles (lo decidió Claude al hacerlo). Hay una prueba que lo cuida. Esos portales siguen yendo al celular del cliente.

- **Verificación que contesta una persona** (31/dic/2026): si sale y ella está en la app, el portal se vuelve a abrir en
  Browserless y la contesta ahí (`motor.con_cambio_de_navegador`). Nunca después de «Facturar»; máximo 3 veces por ticket.
  Si la sesión se corta o no alcanza el tiempo, le sale otra vez en el servidor. Basta con `BROWSERLESS_TOKEN`: con el plan
  gratis (2 minutos) entra solo si la receta ya está completa; para portales que llena la IA hace falta
  `BROWSERLESS_SEGUNDOS` de 300 o más. No aplica a la verificación invisible (Costco), a las letras que se escriben, ni a
  los portales que bloquean bots.
- También se puede pedir para todo un comercio con `usa_browserless: true` en su receta. Hoy ninguna lo tiene.
- Al arrancar con la llave puesta se prueba solo (abre tres portales, sin llenar nada) y deja el resultado en
  `app_config.browserless_prueba`.
- **Probar con un captcha de verdad** (`backend/prueba_captcha.py`): con un ticket ya facturado, abre su portal en Browserless
  y le pide el código a la persona, sin llegar a emitir. Se pide en `app_config.browserless_captcha`; ahí queda el resultado.
- Las recetas con `usa_browserless: true` no emiten con el plan gratis: la sesión se puede cortar a la mitad.
- Los datos fiscales del cliente pasan por esa empresa: debe estar en el aviso de privacidad antes de usarlo con clientes.

## Pendientes

### Del dueño
- PR abiertos: #78, #80, #143 y #163 son arreglos viejos del doctor; revisar si aportan algo antes de cerrarlos.
- Reinstalar una vez la app de iPhone desde Xcode para que después se actualice sola (y cada 7 días por la cuenta gratuita).
- Seguridad: borrar archivos `.json` de claves descargados; rotar las claves de Firebase, de la tarea automática y
  de los avisos.

### Del bot (por prioridad)
1. **Costco, segunda pantalla.** El guion solo llena la primera. La página ya trae los campos de la que sigue: `razonSocial`,
   `codigoPostal`, `regimenFiscal`, `usoCFDI`, `correo`, `correoConfirmacion` y el botón «Solicitar». Falta confirmar con una
   factura real qué valores usan las listas y qué texto sale al final.
2. **La Mexicana (Power Sphere) y Patio Santa Fe**: solo tienen datos para copiar; falta su guion.
3. Si el ticket no trae la dirección del portal, buscarla en internet.
4. Avisar al subir la foto si el ticket salió cortado.
5. Tablero con el % de tickets que salen a la primera, por semana.
6. Facturados sin XML: solo se recuperan en los comercios cuya receta tiene `recuperar:`.
7. Una sesión del doctor que se queda en `corriendo` no se cierra sola (`doctor_sesiones`).

### Para vender
Cuenta de Apple Developer; aviso de privacidad, términos y cobro; pasar del plan de Claude a la API; dominio propio;
WhatsApp Business Platform (oficial) si hay suficientes comercios que facturan por WhatsApp.

## Cómo trabajar si hay varias IAs o personas

- Repartir áreas para no tocar los mismos archivos a la vez (p. ej. una la app, otra las recetas).
- Todo por rama + PR con descripción clara. Con otro nombre de rama que no sea `arreglo-claude/…`, el dueño aprueba y mezcla.
- Antes de empezar: `git pull`, leer este archivo y los PR recientes.

### Primer día de alguien nuevo

1. Clonar y correr las pruebas (Python 3.12), sin necesidad de ninguna llave:
   ```
   cd bot && python -m venv .venv && . .venv/bin/activate
   pip install -r requirements.txt && python -m playwright install --with-deps chromium
   python -m pytest pruebas -q        # unas 320 pruebas, ~3 min
   ```
2. Para cambios de recetas, guiones o la app basta con esto: se trabaja con pruebas y páginas de ejemplo.
3. **Accesos** que solo da el dueño, y solo si la tarea los pide: colaborador en GitHub, miembro del proyecto en Supabase y
   servidor. Con usuario propio cada quien; no compartir las llaves del dueño. La base tiene datos fiscales de personas reales.
4. Lo que se mezcla a `main` llega solo: a la web en ~1 min y al servidor en ~5 min. No hay ambiente de pruebas aparte.
