/* Factura — app del usuario (PWA). Habla directo con Supabase; las reglas de seguridad viven en la base (RLS).
   Fase 1: el usuario sube el ticket con sus datos; la factura la emite el equipo (o el bot) y aparece aquí. */

const SUPABASE_URL = "https://cfvpgyxloxdrdsgpgqnn.supabase.co";
const SUPABASE_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImNmdnBneXhsb3hkcmRzZ3BncW5uIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTYzMzg2MTksImV4cCI6MjExMTkxNDYxOX0.0EdXwNJin3LQfktfzRZcCHn3aZmvxD1caWGnHwLP1qE";
const sb = supabase.createClient(SUPABASE_URL, SUPABASE_KEY, { auth: { persistSession: true, autoRefreshToken: true } });

/* ------------------------------------------------------------------ catálogos */
const ESTADOS = {
  subido:           { t: "Recibido",             c: "p-info" },
  leido:            { t: "Revisa los datos",     c: "p-warn" },
  en_cola:          { t: "En cola",              c: "p-info p-run" },
  procesando:       { t: "En el portal",         c: "p-info p-run" },
  listo:            { t: "Listo para facturar",  c: "p-acc" },
  por_emitir:       { t: "Facturando",           c: "p-info p-run" },
  facturado:        { t: "Facturado",            c: "p-ok" },
  requiere_usuario: { t: "Necesita tu ayuda",    c: "p-warn" },
  rechazado:        { t: "Rechazado",            c: "p-bad" },
  manual:           { t: "En proceso",           c: "p-info p-run" },
  error:            { t: "En proceso",           c: "p-info p-run" },
  vencido:          { t: "Vencido",              c: "p-muted" },
};
const SIN_FACTURA = { t: "Sin factura en línea", c: "p-muted" };
// Lo que ve el cliente: nada de detalles internos (selectores, recetas, "ajustando el portal"...). Si el mensaje del
// bot suena técnico, se cambia por uno genérico; los mensajes claros del portal ("ticket no encontrado") sí se muestran.
const TECNICO = /clic|selector|receta|agente|doctor|ajustando|revisamos|revisando|portal no mostr|no encontr[ée] '|timeout|error:|[\[\]{}<>]|#[a-z_]/i;
function mensajeCliente(m) {
  if (!m) return "";
  return TECNICO.test(m) ? "El portal no aceptó el ticket. Revisa que los datos coincidan con tu ticket." : m;
}
const USOS = [["G03", "Gastos en general"], ["G01", "Adquisición de mercancías"], ["D01", "Honorarios médicos"],
              ["S01", "Sin efectos fiscales"]];
const REGIMENES = [["612", "612 · Act. empresariales y profesionales"], ["626", "626 · RESICO"],
                   ["605", "605 · Sueldos y salarios"], ["606", "606 · Arrendamiento"], ["601", "601 · Persona moral"]];
const FORMAS_PAGO = [["04", "Tarjeta de crédito"], ["28", "Tarjeta de débito"], ["01", "Efectivo"], ["03", "Transferencia"]];

// Qué datos pide cada portal además de fecha, total y forma de pago: [campo, etiqueta, ayuda]
const CAMPOS = {
  alsea:           [["folio", "No. de ticket", "9 dígitos, «No de Ticket»"], ["sucursal_codigo", "Tienda", "5 dígitos, «TIENDA 11634»"]],
  walmart:         [["tc", "TC#", "21 dígitos, junto al código de barras"], ["tr", "TR#", "5 dígitos, con el cero inicial"]],
  oxxo:            [["folio", "Folio de venta", "«Fol_Vta»"], ["id_venta", "ID de venta", "«ID=», p. ej. 10MEX50JCT1"]],
  chedraui:        [["folio_largo", "Folio", "20 dígitos, junto al código de barras"]],
  sanborns:        [["folio", "Número de ticket", "18 dígitos"]],
  toks:            [["codigo_facturacion", "Ticket (datos para factura)", "El de «Datos para Factura», no el folio B"]],
  centro_santa_fe: [["folio", "Recibo", "p. ej. 20180600001/0307960"]],
  powersphere:     [["folio", "Recibo", "p. ej. 2018001000001/0329037"]],
  expo_santa_fe:   [["folio", "Boleto num.", "p. ej. 26EXPEB08004011864"]],
  g500:            [["folio", "Folio", "Sin los ceros de la izquierda"], ["web_id", "WebID", "p. ej. 00121-0081-00EYUE-4"],
                    ["permiso_cre", "Permiso CRE", "p. ej. PL/4905/EXP/ES/2015"]],
  cinemex:         [["folio", "Folio / código", ""]],
  tendam:          [["folio", "Factura simplificada", "El número de 18 dígitos"]],
  _otro:           [["comercio", "Comercio", "Nombre como aparece en el ticket"], ["folio", "Folio o código de facturación", ""],
                    ["portal", "Página para facturar", "Si el ticket la trae"]],
};

const ETIQUETAS = { fecha: "fecha", folio: "folio", id_venta: "ID venta", sucursal_codigo: "tienda", tc: "TC#", tr: "TR#",
  folio_largo: "folio", codigo_facturacion: "ticket", web_id: "WebID", permiso_cre: "permiso CRE", portal: "portal" };

/* ------------------------------------------------------------------ utilidades */
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const hoyISO = () => { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10); };
const diasA = s => Math.round((new Date(s + "T12:00:00") - new Date(hoyISO() + "T12:00:00")) / 864e5);
const pesos = n => n == null || n === "" ? "—" : "$" + Number(n).toLocaleString("es-MX", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fechaCorta = s => {
  if (!s) return "—";
  const d = new Date(String(s).slice(0, 10) + "T12:00:00");
  return d.toLocaleDateString("es-MX", { day: "numeric", month: "short", ...(d.getFullYear() !== new Date().getFullYear() ? { year: "numeric" } : {}) });
};
function toast(m) { const t = $("toast"); t.textContent = m; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => t.hidden = true, 3200); }
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() :
  "xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx".replace(/x/g, () => Math.floor(Math.random() * 16).toString(16)));

/* ------------------------------------------------------------------ estado */
let usuario = null, perfil = null, perfiles = [], comercios = [], tickets = [], facturas = [];
// Operador: quien resuelve los códigos de seguridad de los portales en lugar del cliente.
// oper.hay = hay operador (el cliente no ve códigos); oper.soy = este usuario es operador; codigos = tickets ajenos que esperan código
let oper = { soy: false, hay: false }, codigos = [];
let nuevoPerfil = false;   // el formulario de perfil está agregando otro RFC
let vista = "inicio", filtro = null, abierto = null, foto = null, modoLogin = "entrar";
const urls = {};   // caché de URLs firmadas

// Las rutas en la base van como "bucket/usuario/archivo" (igual que el worker)
async function urlFirmada(ruta, { cache = true } = {}) {
  if (!ruta) return null;
  if (cache && urls[ruta] && urls[ruta].vence > Date.now()) return urls[ruta].url;
  const [bucket, ...resto] = ruta.split("/");
  const { data } = await sb.storage.from(bucket).createSignedUrl(resto.join("/"), 3600);
  if (data && cache) urls[ruta] = { url: data.signedUrl, vence: Date.now() + 3500e3 };
  return data?.signedUrl || null;
}

async function cargar() {
  const [p, c, t, f, o] = await Promise.all([
    sb.from("perfiles_fiscales").select("*").order("creado"),
    sb.from("comercios").select("clave,nombre,rfcs,modo,nota").order("nombre"),
    sb.from("tickets").select("*").order("creado", { ascending: false }),
    sb.from("facturas").select("*").order("creado", { ascending: false }),
    sb.rpc("info_operador"),
  ]);
  perfiles = p.data || []; perfil = perfiles.find(x => x.predeterminado) || perfiles[0] || null; comercios = c.data || []; facturas = f.data || [];
  if (!o.error && o.data) oper = o.data;
  const todos = t.data || [];
  tickets = todos.filter(x => !usuario || x.user_id === usuario.id);
  codigos = oper.soy ? todos.filter(x => usuario && x.user_id !== usuario.id) : [];
}

/* ------------------------------------------------------------------ avisos al celular (Web Push) */
const pushPosible = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const esIOS = () => /iphone|ipad|ipod/i.test(navigator.userAgent);
const instalada = () => window.matchMedia?.("(display-mode: standalone)").matches || navigator.standalone === true;

const esAndroidNativa = () => esNativa() && window.Capacitor?.getPlatform?.() === "android";
function cajaAvisos(siempre = false) {
  // Android nativa: avisos con Firebase (FCM). iPhone nativa: necesitan la cuenta de paga de Apple; ahí se usa la web.
  if (esAndroidNativa()) {
    if (localStorage.getItem("avisosAndroid") === "si")
      return siempre ? `<div class="caja"><p class="mini">Avisos activados en este teléfono.</p></div>` : "";
    return `<div class="caja aviso"><p><b>Activa los avisos</b> para enterarte cuando un portal pida tu código o tu factura esté lista.</p>
      <button class="btn prim full" data-avisos>Activar avisos</button></div>`;
  }
  if (esNativa()) return "";
  if (pushPosible() && Notification.permission === "granted")
    return siempre ? `<div class="caja"><p class="mini">🔔 Avisos activados en este dispositivo.</p></div>` : "";
  if (!pushPosible())
    return esIOS() && !instalada()
      ? `<div class="caja aviso"><p><b>Activa los avisos</b> para enterarte cuando un portal pida tu código.</p>
           <p class="mini">En iPhone: toca Compartir → «Agregar a pantalla de inicio», abre la app desde ahí y vuelve aquí.</p></div>`
      : (siempre ? `<div class="caja"><p class="mini">Este navegador no permite avisos.</p></div>` : "");
  if (Notification.permission === "denied")
    return siempre ? `<div class="caja"><p class="mini">Bloqueaste los avisos; actívalos en los ajustes del navegador para esta app.</p></div>` : "";
  return `<div class="caja aviso"><p><b>Activa los avisos</b> para enterarte cuando un portal pida tu código o tu factura esté lista.</p>
    <button class="btn prim full" data-avisos>Activar avisos</button></div>`;
}

function b64aBytes(b64) {
  const s = atob((b64 + "=".repeat((4 - b64.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(s, c => c.charCodeAt(0));
}

let llaveAvisos = null;
const pedirLlave = () => llaveAvisos || (llaveAvisos = sb.rpc("vapid_publica").then(r => r.data || null));

// Android nativa: Firebase entrega los avisos; el token se guarda como "fcm:<token>" junto a las suscripciones web
let escuchaFcm = false;
async function suscribirAndroid(pedirPermiso) {
  const PN = window.Capacitor?.Plugins?.PushNotifications;
  if (!PN || !usuario) return false;
  let st = await PN.checkPermissions();
  if (st.receive === "prompt" && pedirPermiso) st = await PN.requestPermissions();
  if (st.receive !== "granted") return false;
  if (!escuchaFcm) {
    escuchaFcm = true;
    PN.addListener("registration", async ({ value }) => {
      const r = await sb.rpc("guardar_suscripcion", { p_endpoint: "fcm:" + value, p_p256dh: "fcm", p_auth: "fcm" });
      if (!r.error) { localStorage.setItem("avisosAndroid", "si"); pintarSuave(); }
    });
    PN.addListener("registrationError", e => toast("No se pudieron activar los avisos: " + (e?.error || e)));
    // Tocar el aviso: abre el ticket (y pide el código si hacía falta), igual que en la web
    PN.addListener("pushNotificationActionPerformed", ({ notification }) => {
      const d = notification?.data || {};
      if (!d.ticket) return;
      history.replaceState(null, "", location.pathname + "?ticket=" + d.ticket + (d.accion ? "&accion=" + d.accion : ""));
      abrirDesdeAviso();
    });
  }
  await PN.register();
  return true;
}

async function suscribirAvisos(pedirPermiso) {
  if (esAndroidNativa()) return suscribirAndroid(pedirPermiso);
  if (!pushPosible() || !usuario) return false;
  if (pedirPermiso && Notification.permission === "default") await Notification.requestPermission();
  if (Notification.permission !== "granted") return false;
  const llave = await pedirLlave();
  if (!llave) { llaveAvisos = null; return false; }
  // El registro que ya existe sirve; no hace falta esperar a que se active una versión nueva de la app
  const reg = (await navigator.serviceWorker.getRegistration()) || await navigator.serviceWorker.ready;
  let sus = await reg.pushManager.getSubscription();
  if (!sus) sus = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64aBytes(llave) });
  const j = sus.toJSON();
  const r = await sb.rpc("guardar_suscripcion", { p_endpoint: j.endpoint, p_p256dh: j.keys.p256dh, p_auth: j.keys.auth });
  return !r.error;
}

// Al tocar un aviso: ?ticket=<id>&accion=resolver|codigo abre el ticket (y pide el código si hacía falta)
async function abrirDesdeAviso() {
  const q = new URLSearchParams(location.search);
  const id = q.get("ticket");
  if (!id) return;
  history.replaceState(null, "", location.pathname);
  const t = buscar(id);
  if (!t) return;
  vista = "tickets"; abierto = id; pintar();
  // Aviso de «escribe el código» tocado tarde: ese código ya caducó; se abre el portal otra vez para uno nuevo
  if (["resolver", "codigo"].includes(q.get("accion")) && t.falta_codigo && !t.captcha_pedido) {
    const r = await sb.rpc("resolver_codigo", { p_id: id });
    if (r.data === "en_cola") { t.estado = "en_cola"; pintar(); toast("Abriendo el portal; en unos segundos aparece el código."); }
  }
}

/* ------------------------------------------------------------------ vistas */
const V = $("vista");
// Cada RFC ve solo lo suyo
const buscar = id => tickets.find(x => x.id === id) || codigos.find(x => x.id === id);
// El cliente no ve los códigos de seguridad cuando hay operador: los resuelve él
const ocultarCodigo = t => oper.hay && !oper.soy && t.user_id === usuario?.id;
const misTickets = () => perfil ? tickets.filter(t => !t.perfil_id || t.perfil_id === perfil.id) : tickets;
const misFacturas = () => { const ids = new Set(misTickets().map(t => t.id)); return facturas.filter(f => ids.has(f.ticket_id)); };
const corto = n => String(n || "").split(" ").slice(0, 1).join(" ").toLowerCase().replace(/^./, c => c.toUpperCase());
const iniciales = n => String(n || "?").split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0]).join("").toUpperCase();
// Repinta sin perder lo que el usuario está escribiendo ni el desplazamiento (avisos en vivo)
function pintarSuave() {
  const activo = document.activeElement;
  if (activo && activo.closest?.("#vista form") && ["INPUT", "TEXTAREA", "SELECT"].includes(activo.tagName)) {
    if (abierto) pintarHoja();      // la hoja del ticket sí se actualiza; la vista con el formulario espera
    return;
  }
  const y = window.scrollY;
  pintar();
  window.scrollTo(0, y);
}

function pintar() {
  const dentro = !!usuario;
  $("encabezado").hidden = !dentro; $("barra").hidden = !dentro || !perfil;
  if (!dentro) { V.innerHTML = vLogin(); $("capaHoja").innerHTML = ""; return; }
  if (!perfil) vista = "perfil";
  document.querySelectorAll("nav.barra [data-ir]").forEach(b => b.setAttribute("aria-current", b.dataset.ir === vista ? "page" : "false"));
  $("chipPerfil").hidden = !perfil;
  if (perfil) $("chipPerfil").innerHTML = `<span class="ini">${esc(iniciales(perfil.nombres || perfil.nombre))}</span><span class="txt">${esc(corto(perfil.nombres || perfil.nombre))} · <span class="mono">${esc(perfil.rfc)}</span></span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>`;
  const titulos = { inicio: [`Hola, ${corto(perfil?.nombres || perfil?.nombre) || ""}`, ""],
                    tickets: ["Tickets", "Toma la foto y nosotros pedimos la factura."],
                    nuevo: ["Nuevo ticket", "Foto clara, ticket completo y sin dobleces."],
                    facturas: ["Facturas", "Todas tus facturas en un solo lugar."],
                    perfil: nuevoPerfil ? ["Otro RFC", "Para facturar también a otra persona o empresa."]
                      : [perfil ? "Perfil fiscal" : "Bienvenido", perfil ? "Tal como aparece en tu constancia." : "Primero, tus datos fiscales. Solo se capturan una vez."] };
  $("titulo").textContent = titulos[vista][0]; $("subtitulo").textContent = titulos[vista][1]; $("subtitulo").hidden = !titulos[vista][1];
  V.innerHTML = ({ inicio: vInicio, tickets: vTickets, nuevo: vNuevo, facturas: vFacturas, perfil: vPerfil })[vista]();
  if (vista === "nuevo") pintarCamposComercio();
  if (abierto) pintarHoja(); else $("capaHoja").innerHTML = "";
}

function vLogin() {
  const crear = modoLogin === "crear";
  return `<form class="login" id="fLogin">
    <div class="marca">Factura</div>
    <p class="sub">Toma la foto del ticket y nosotros pedimos la factura.</p>
    <label class="campo" for="lCorreo">Correo<input id="lCorreo" type="email" autocomplete="email" required></label>
    <label class="campo" for="lPass">Contraseña${crear ? " (mínimo 8 caracteres)" : ""}<input id="lPass" type="password" autocomplete="${crear ? "new-password" : "current-password"}" minlength="${crear ? 8 : 1}" required></label>
    <button class="btn prim full" type="submit">${crear ? "Crear cuenta" : "Entrar"}</button>
    <button class="enlace" type="button" data-modo-login="${crear ? "entrar" : "crear"}">${crear ? "Ya tengo cuenta" : "Crear una cuenta"}</button>
    ${crear ? "" : `<button class="enlace" type="button" data-olvide>Olvidé mi contraseña</button>`}
  </form>`;
}

function venceDe(t) {
  if (["facturado", "vencido", "manual"].includes(t.estado) || !t.vence) return "";
  const d = diasA(t.vence);
  if (d < 0) return `<span class="vence-hoy">Venció ${fechaCorta(t.vence)}</span>`;
  if (d <= 3) return `<span class="vence-hoy">Vence ${d === 0 ? "hoy" : "en " + d + " d"}</span>`;
  if (d <= 7) return `<span class="vence-pronto">Vence en ${d} d</span>`;
  return `<span>Vence ${fechaCorta(t.vence)}</span>`;
}
const nombreComercio = t => t.datos?.comercio || comercios.find(c => c.clave === t.comercio_clave)?.nombre || "Ticket por revisar";

function itemTicket(t) {
  const e = ocultarCodigo(t) && (t.captcha_pedido || t.falta_codigo) ? ESTADOS.manual
    : t.captcha_pedido ? { t: "Escribe el código", c: "p-warn p-run" }
    : t.pregunta ? { t: "Te preguntamos algo", c: "p-warn p-run" }
    : enCelular(t) ? { t: "Factúralo tú", c: "p-warn" }
    : t.datos?.sin_factura ? SIN_FACTURA
    : t.falta_codigo && t.estado === "requiere_usuario" ? { t: "Falta el código", c: "p-warn" } : ESTADOS[t.estado];
  return `<li><button class="item" data-abrir="${t.id}">
    <span class="com">${esc(nombreComercio(t))}</span>
    <span class="monto">${pesos(t.total ?? t.datos?.total)}</span>
    <span class="meta"><span class="pill ${e.c}">${e.t}</span><span>${fechaCorta(t.fecha_compra || t.datos?.fecha)}</span>${venceDe(t)}</span>
  </button></li>`;
}

const IVA_FACTURA = f => f.subtotal != null && f.total != null ? Math.max(0, Number(f.total) - Number(f.subtotal)) : 0;
function vInicio() {
  const mes = hoyISO().slice(0, 7), ts = misTickets();
  const delMes = ts.filter(t => t.estado === "facturado" && String(t.fecha_compra || t.datos?.fecha || t.creado).startsWith(mes));
  const total = delMes.reduce((s, t) => s + Number(t.total ?? t.datos?.total ?? 0), 0);
  const ids = new Set(delMes.map(t => t.id));
  const conXml = misFacturas().filter(f => ids.has(f.ticket_id) && f.subtotal != null);
  const iva = conXml.reduce((s, f) => s + IVA_FACTURA(f), 0);
  const pendientes = ts.filter(t => !["facturado", "vencido", "manual"].includes(t.estado)).length;
  const ultimoDia = new Date(Number(mes.slice(0, 4)), Number(mes.slice(5, 7)), 0).getDate();
  const recientes = ts.slice(0, 4);
  const nombreMes = new Date().toLocaleDateString("es-MX", { month: "long" });
  const verRecordatorio = !localStorage.getItem("sinRecordatorioPago");
  return `
    ${cajaAvisos()}
    <section class="mes" aria-label="Resumen de ${nombreMes}">
      <div class="mes-top"><span>${nombreMes[0].toUpperCase() + nombreMes.slice(1)}</span><span class="mes-cnt">${delMes.length} ${delMes.length === 1 ? "factura" : "facturas"}</span></div>
      <div><div class="mes-etq">Facturado este mes</div><div class="mes-total">${pesos(total)}</div></div>
      <div class="mes-datos">
        <div><span>Impuestos</span><b>${conXml.length ? pesos(iva) : "—"}</b></div>
        <button data-ir="tickets"><span>Pendientes</span><b>${pendientes}</b></button>
        <div><span>Cierre</span><b>${ultimoDia} ${nombreMes.slice(0, 3)}</b></div>
      </div>
    </section>
    ${verRecordatorio ? `<div class="recordar">
      <span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="3" y="6" width="18" height="12" rx="2"/><path d="M3 10h18"/></svg></span>
      <p><b>¿Pagaste con tarjeta?</b> Te recordamos subir el ticket al pagar con Apple Pay. <button class="enlace" data-recordatorio>Activar</button></p>
      <button class="x" data-sin-recordatorio aria-label="Ocultar">×</button>
    </div>` : ""}
    <div class="sec-top"><h2>Recientes</h2>${ts.length > 4 ? `<button class="enlace" data-ir="tickets" data-todos>Ver todos</button>` : ""}</div>
    ${recientes.length ? `<ul class="lista">${recientes.map(itemTicket).join("")}</ul>`
      : `<div class="vacio">Aún no tienes tickets. Toca el botón de la cámara para subir el primero.</div>`}`;
}

function vTickets() {
  const ts = misTickets().filter(t => t.estado !== "facturado");
  const accion = ts.filter(t => t.captcha_pedido || t.pregunta || ["leido", "listo", "requiere_usuario", "rechazado"].includes(t.estado) && !t.datos?.sin_factura);
  const pronto = ts.filter(t => t.vence && diasA(t.vence) <= 7 && diasA(t.vence) >= 0);
  const curso = ts.filter(t => ["subido", "en_cola", "procesando", "por_emitir", "error", "manual"].includes(t.estado));
  const grupos = { accion, pronto, curso };
  const lista = (filtro ? grupos[filtro] : ts).slice().sort((a, b) => (a.vence || "9").localeCompare(b.vence || "9"));
  const res = (k, n, txt, cls = "") => `<button class="res ${cls}" data-filtro="${k}" aria-pressed="${filtro === k}"><b>${n}</b><span>${txt}</span></button>`;
  return `
    ${cajaAvisos()}
    ${oper.soy && codigos.length ? `<div class="caja aviso"><p><b>Códigos pendientes de clientes: ${codigos.length}</b></p>
      <p class="mini">Abre uno y toca «Resolver código»: el bot abre el portal y en unos segundos te muestra la imagen.</p>
      <ul class="lista">${codigos.map(itemTicket).join("")}</ul></div>` : ""}
    <div class="resumen">
      ${res("accion", accion.length, "Esperan tu acción", accion.length ? "alerta" : "")}
      ${res("pronto", pronto.length, "Vencen esta semana", pronto.length ? "alerta" : "")}
      ${res("curso", curso.length, "En proceso")}
    </div>
    ${lista.length ? `<ul class="lista">${lista.map(itemTicket).join("")}</ul>`
      : `<div class="vacio">${filtro ? "Nada en este grupo." : "Sin tickets pendientes. Toca la cámara para agregar uno."}</div>`}
    ${filtro ? `<button class="btn full" data-filtro="">Ver todos</button>` : ""}`;
}

function vNuevo() {
  const opciones = comercios.map(c => `<option value="${c.clave}">${esc(c.nombre)}</option>`).join("");
  return `
    ${foto ? (foto.pdf ? `<div class="caja"><b>📄 ${esc(foto.nombre)}</b></div>`
        : foto.partes ? `<div class="partes-ticket">${foto.partes.map((q, i) => `<img class="foto-mini" src="${q.url}" alt="Parte ${i + 1} del ticket">`).join("")}
            <p class="mini">Ticket largo en ${foto.partes.length} partes</p></div>`
        : `<img class="foto-mini" src="${foto.url}" alt="Foto del ticket">`)
        + (foto.calidad?.problemas?.length && !foto.aceptada
            ? `<div class="caja aviso"><p><b>La foto ${esc(foto.calidad.problemas.join(" y "))}.</b> Podríamos leer mal un número y el portal rechazaría el ticket.</p>
                 <p class="mini">Tip: ticket plano, buena luz sin reflejos y el celular quieto, sin acercarte de más.</p>
                 <div class="dos"><button class="btn prim" data-escanear>Tomar otra</button><input id="inFoto" type="file" accept="image/*" capture="environment" hidden>
                 <button class="btn" data-usar-asi>Usar así</button></div></div>`
            : `<button class="btn full" data-otra>Cambiar</button>`)
      : `<button type="button" class="subir" data-escanear>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>
          <b style="color:var(--ink)">Escanear ticket</b>
          <span class="mini">${esNativa() ? "Apunta al ticket. Si es largo, toma varias fotos de arriba a abajo." : "Apunta al ticket: lo detectamos y tomamos la foto solos."}</span>
        </button>
        <input id="inFoto" type="file" accept="image/*" capture="environment" hidden>
        <label class="btn full" for="inArchivo" style="margin-top:8px">Subir fotos o PDF (puedes elegir varios)
          <input id="inArchivo" type="file" accept="image/*,application/pdf,.pdf" multiple hidden></label>`}
    <form class="caja" id="fTicket">
      <p class="mini">Con la foto basta. Nosotros leemos el ticket y hacemos la factura.</p>
      <details><summary class="mini">Agregar datos a mano (opcional)</summary>
      <label class="campo" for="tPago">Forma de pago
        <select id="tPago"><option value="">Como diga el ticket</option>${FORMAS_PAGO.map(([c, n]) => `<option value="${c}">${n}</option>`).join("")}</select></label>
      <label class="campo" for="tCom">Comercio
        <select id="tCom"><option value="">Elige…</option>${opciones}<option value="_otro">Otro comercio</option></select></label>
      <div id="camposCom"></div>
      <div class="dos">
        <label class="campo" for="tFecha">Fecha de compra<input id="tFecha" type="date" max="${hoyISO()}"></label>
        <label class="campo" for="tTotal">Total<input class="mono" id="tTotal" type="number" step="0.01" min="0" inputmode="decimal"></label>
      </div>
      </details>
      <label class="campo" for="tNota">Nota (opcional)<textarea id="tNota" placeholder="Algo que debamos saber del ticket"></textarea></label>
      <button class="btn prim full" type="submit" id="bEnviar"${foto ? "" : " disabled"}>Enviar ticket</button>
    </form>`;
}

function pintarCamposComercio() {
  const sel = $("tCom"); if (!sel) return;
  const c = comercios.find(x => x.clave === sel.value);
  const campos = CAMPOS[sel.value] || (sel.value ? [["folio", "Folio o código de facturación", ""]] : []);
  $("camposCom").innerHTML = (c?.nota ? `<p class="mini">${esc(c.nota)}</p>` : "") + campos.map(([k, et, ay]) =>
    `<label class="campo" for="c_${k}">${et}${ay ? ` <span class="mini">· ${esc(ay)}</span>` : ""}
       <input class="mono" id="c_${k}" data-campo="${k}" type="text" autocomplete="off"></label>`).join("");
}

const itemFactura = f => `<li><button class="item" data-factura="${f.id}">
    <span class="com">${esc(f.emisor_nombre || f.emisor_rfc)}</span><span class="monto">${pesos(f.total)}</span>
    <span class="meta">${f.porCorreo ? `<span class="pill p-warn">Revisa tu correo</span>` : `<span class="pill p-ok">${esc(f.uso_cfdi || "")}</span>`}<span class="mono">${esc((f.serie || "") + (f.folio || ""))}</span><span>${fechaCorta(f.fecha_emision || f.creado)}</span></span>
  </button></li>`;

function porAnioYMes(lista) {
  // Agrupa por año y luego por mes (fecha local de emisión), del más reciente al más antiguo
  const fechaDe = f => new Date(f.fecha_emision || f.creado);
  const grupos = new Map();
  for (const f of lista) {
    const d = fechaDe(f), anio = d.getFullYear(), mes = d.getMonth();
    if (!grupos.has(anio)) grupos.set(anio, new Map());
    const meses = grupos.get(anio);
    if (!meses.has(mes)) meses.set(mes, []);
    meses.get(mes).push(f);
  }
  const suma = xs => xs.reduce((s, f) => s + Number(f.total || 0), 0);
  return [...grupos.entries()].sort((a, b) => b[0] - a[0]).map(([anio, meses]) => {
    const todasAnio = [...meses.values()].flat();
    return `<section class="grupo-anio">
      <div class="cab-anio"><b>${anio}</b><span class="mono">${pesos(suma(todasAnio))} · ${todasAnio.length} ${todasAnio.length === 1 ? "factura" : "facturas"}</span></div>
      ${[...meses.entries()].sort((a, b) => b[0] - a[0]).map(([mes, fs]) => {
        const nombre = new Date(anio, mes, 1).toLocaleDateString("es-MX", { month: "long" });
        return `<details class="grupo-mes" ${anio === new Date().getFullYear() && mes === new Date().getMonth() ? "open" : ""}>
          <summary><span class="mes">${nombre}</span><span class="mono">${pesos(suma(fs))} · ${fs.length}</span></summary>
          <ul class="lista">${fs.map(itemFactura).join("")}</ul></details>`;
      }).join("")}
    </section>`;
  }).join("");
}

function vFacturas() {
  const mes = hoyISO().slice(0, 7);
  // Facturas emitidas cuyo portal no entregó archivos (llegan por correo): también cuentan
  const facturas = misFacturas(), tickets = misTickets();
  const conFactura = new Set(facturas.map(f => f.ticket_id));
  const porCorreo = tickets.filter(t => t.estado === "facturado" && !conFactura.has(t.id)).map(t => ({
    id: "t-" + t.id, ticket_id: t.id, emisor_nombre: nombreComercio(t), total: t.total ?? t.datos?.total,
    creado: t.actualizado || t.creado, porCorreo: true }));
  const todas = [...facturas, ...porCorreo].sort((a, b) => String(b.fecha_emision || b.creado).localeCompare(String(a.fecha_emision || a.creado)));
  const delMes = todas.filter(f => (f.fecha_emision || f.creado || "").startsWith(mes));
  const suma = delMes.reduce((s, f) => s + Number(f.total || 0), 0);
  return `
    <div class="caja">
      <span class="etq">${new Date().toLocaleDateString("es-MX", { month: "long", year: "numeric" })}</span>
      <div><b class="mono" style="font-size:1.35rem">${pesos(suma)}</b><div class="mini">${delMes.length} ${delMes.length === 1 ? "factura" : "facturas"} este mes</div></div>
      <p class="mini">Qué es deducible lo define tu contador; aquí solo se suman los totales.</p>
    </div>
    ${todas.length ? porAnioYMes(todas) : `<div class="vacio">Aún no hay facturas.</div>`}`;
}

const DOMICILIO = [["calle", "Calle"], ["num_ext", "Número exterior"], ["num_int", "Número interior"], ["colonia", "Colonia"],
  ["municipio", "Municipio o alcaldía"], ["estado", "Estado"], ["telefono", "Teléfono"]];

function vPerfil() {
  const p = (!nuevoPerfil && perfil) || { regimen: "612", uso_cfdi: "G03", uso_cfdi_modo: "fijo", correo: usuario?.email };
  const otros = !nuevoPerfil && perfiles.length ? `<div class="caja"><span class="etq">Tus RFC</span>
      <ul class="rfcs">${perfiles.map(x => `<li><button data-usar-perfil="${x.id}" aria-pressed="${x.id === perfil?.id}">
        <span class="ini">${esc(iniciales(x.nombres || x.nombre))}</span><span><b>${esc(x.nombre)}</b><span class="mono mini">${esc(x.rfc)}</span></span>
        ${x.id === perfil?.id ? `<span class="pill p-acc">En uso</span>` : ""}</button></li>`).join("")}</ul>
      <button class="btn full" data-nuevo-perfil>Agregar otro RFC</button></div>` : "";
  return `${otros}
    <form class="caja" id="fPerfil">
      <span class="etq">Datos fiscales</span>
      <label class="campo" for="pRfc">RFC<input class="mono" id="pRfc" type="text" value="${esc(p.rfc)}" autocomplete="off" required></label>
      <label class="campo" for="pNom">Nombre completo (como en la constancia)<input id="pNom" type="text" value="${esc(p.nombre)}" required></label>
      <div class="dos">
        <label class="campo" for="pNombres">Nombre(s)<input id="pNombres" type="text" value="${esc(p.nombres)}"></label>
        <label class="campo" for="pApellidos">Apellidos<input id="pApellidos" type="text" value="${esc(p.apellidos)}"></label>
      </div>
      <div class="dos">
        <label class="campo" for="pCp">Código postal<input class="mono" id="pCp" type="text" inputmode="numeric" value="${esc(p.cp)}" required></label>
        <label class="campo" for="pReg">Régimen
          <select id="pReg">${REGIMENES.map(([v, n]) => `<option value="${v}" ${p.regimen === v ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      </div>
      <label class="campo" for="pCor">Correo para recibir facturas<input id="pCor" type="email" value="${esc(p.correo)}" required></label>
      <label class="campo" for="pUso">Uso de CFDI para todos los tickets
        <select id="pUso">${USOS.map(([c, n]) => `<option value="${c}" ${p.uso_cfdi === c ? "selected" : ""}>${c} · ${n}</option>`).join("")}</select></label>
      <div class="campo">Constancia de situación fiscal (PDF)
        <span class="mini">${p.constancia_path ? "✓ Guardada. Con ella llenamos tu domicilio fiscal y la mandamos a los comercios que la piden." : "Opcional: algunos comercios la piden. Con ella llenamos tu domicilio solos."}</span>
        ${(p.datos_extra || {}).constancia_aviso ? `<span class="mini" style="color:var(--err,#b00)">Ojo: ${esc(p.datos_extra.constancia_aviso)}.</span>` : ""}
        ${p.id ? `<label class="btn full" for="pCsf">${p.constancia_path ? "Cambiar constancia" : "Subir constancia"}</label>
          <input id="pCsf" type="file" accept="application/pdf,.pdf" hidden>` : `<span class="mini">Guarda tus datos primero para poder subirla.</span>`}
      </div>
      <details${Object.keys(p.datos_extra || {}).length ? " open" : ""}><summary class="mini">Domicilio fiscal (solo algunos portales lo piden; si falta, te lo preguntamos)</summary>
        ${DOMICILIO.map(([k, n]) => `<label class="campo" for="pX_${k}">${n}<input id="pX_${k}" data-extra="${k}" type="text" value="${esc((p.datos_extra || {})[k] || "")}"></label>`).join("")}
      </details>
      <button class="btn prim full" type="submit">${nuevoPerfil ? "Agregar RFC" : perfil ? "Guardar cambios" : "Guardar y empezar"}</button>
      ${nuevoPerfil ? `<button class="btn full" type="button" data-cancelar-perfil>Cancelar</button>` : ""}
    </form>
    ${cajaAvisos(true)}
    <p class="mini">Sesión: ${esc(usuario?.email)}</p>
    <button class="btn full" data-salir>Cerrar sesión</button>`;
}

/* ------------------------------------------------------------------ corregir lo leído */
function formCorregir(t) {
  const d = { ...(t.datos || {}), ...(t._borrador || {}) }, clave = t._borrador?.comercio_clave ?? t.comercio_clave ?? "";
  const faltan = new Set(d.faltan || []);
  const marca = k => faltan.has(k) ? " falta" : "";
  const opciones = comercios.map(c => `<option value="${c.clave}"${c.clave === clave ? " selected" : ""}>${esc(c.nombre)}</option>`).join("");
  const campos = (CAMPOS[clave] || [["folio", "Folio o código de facturación", ""]]).map(([k, et, ay]) =>
    `<label class="campo${marca(k)}" for="k_${k}">${et}${ay ? ` <span class="mini">· ${esc(ay)}</span>` : ""}
       <input class="mono" id="k_${k}" data-corr="${k}" type="text" autocomplete="off" value="${esc(d[k] ?? "")}"></label>`).join("");
  return `<div class="caja ${t.estado === "rechazado" ? "error" : "aviso"}">
      <p>${esc(mensajeCliente(t.mensaje) || "Revisa los datos que leímos del ticket.")}</p>
      <label class="campo${marca("comercio_clave")}" for="kCom">Comercio<select id="kCom"><option value="">No está en la lista: que el bot lo busque</option>${opciones}</select></label>
      ${campos}
      <div class="dos">
        <label class="campo${marca("fecha")}" for="kFecha">Fecha<input id="kFecha" type="date" max="${hoyISO()}" value="${esc(d.fecha || "")}"></label>
        <label class="campo${marca("total")}" for="kTotal">Total<input class="mono" id="kTotal" type="number" step="0.01" inputmode="decimal" value="${d.total ?? ""}"></label>
      </div>
      <label class="campo" for="kPago">Forma de pago<select id="kPago"><option value="">Como diga el ticket</option>
        ${FORMAS_PAGO.map(([c, n]) => `<option value="${c}"${c === d.forma_pago_sat ? " selected" : ""}>${n}</option>`).join("")}</select></label>
      <button class="btn prim full" data-confirmar>Confirmar y facturar</button></div>`;
}

async function confirmarTicket(t) {
  const clave = $("kCom").value;   // vacío = comercio nuevo: el bot busca el portal impreso en el ticket
  if (!$("kFecha").value || !$("kTotal").value) return toast("Falta la fecha o el total.");
  const c = comercios.find(x => x.clave === clave);
  const datos = { ...(t.datos || {}), comercio_clave: clave || undefined, comercio: c?.nombre || t.datos?.comercio || "", fecha: $("kFecha").value,
                  total: Number($("kTotal").value), faltan: [] };
  if (c?.rfcs?.[0]) datos.rfc_emisor = c.rfcs[0];
  if ($("kPago").value) datos.forma_pago_sat = $("kPago").value; else delete datos.forma_pago_sat;
  document.querySelectorAll("[data-corr]").forEach(i => { if (i.value.trim()) datos[i.dataset.corr] = i.value.trim(); });
  const r = await sb.rpc("confirmar_ticket", { p_id: t.id, p_uso_cfdi: t.uso_cfdi || perfil?.uso_cfdi || null, p_datos: datos });
  if (r.error) return toast("No se pudo confirmar: " + r.error.message);
  Object.assign(t, r.data); pintar(); toast("Listo, lo estamos facturando");
}

async function subirAdjuntos(archivos) {
  const t = buscar(abierto); if (!t) return;
  const validos = archivos.filter(a => /\.(pdf|xml)$/i.test(a.name));
  if (!validos.length) return toast("Sube la factura en PDF o XML.");
  toast("Subiendo…");
  const rutas = [];
  for (const [i, a] of validos.entries()) {
    const ext = a.name.toLowerCase().endsWith(".xml") ? "xml" : "pdf";
    const ruta = `${usuario.id}/${t.id}/factura-${Date.now()}-${i}.${ext}`;
    const up = await sb.storage.from("tickets").upload(ruta, a, { contentType: ext === "xml" ? "application/xml" : "application/pdf" });
    if (up.error) return toast("No se pudo subir: " + up.error.message);
    rutas.push("tickets/" + ruta);
  }
  const r = await sb.rpc("adjuntar_factura", { p_id: t.id, p_rutas: rutas });
  if (r.error) return toast("No se pudo: " + r.error.message);
  Object.assign(t, r.data); pintar(); toast("Recibida: la estamos revisando");
}

/* ------------------------------------------------------------------ hoja de detalle */
// El portal pidió algo que no teníamos: texto libre o la misma lista de opciones del portal
function formPregunta(t) {
  const q = t.pregunta || {};
  const campos = (q.campos || []).map((c, i) => {
    const id = `qCampo${i}`, sel = esc(c.sel), val = c.valor || "";
    const control = c.opciones
      ? `<select id="${id}" data-preg="${sel}"><option value="">Elige…</option>${c.opciones.map(([v, txt]) =>
          `<option value="${esc(v)}"${String(v) === String(val) ? " selected" : ""}>${esc(txt)}</option>`).join("")}</select>`
      : `<input id="${id}" type="text" data-preg="${sel}" value="${esc(val)}" autocomplete="off">`;
    return `<label class="campo" for="${id}">${esc(c.etiqueta || "Dato")}${control}</label>`;
  }).join("");
  return `<div class="caja aviso"><p><b>${esc(q.motivo || "El portal pide un dato")}</b></p>
      <p class="mini">Lo llenamos en el portal con lo que escribas. Si un dato no aplica (p. ej. número interior), déjalo vacío.</p>
      ${q.captura ? `<details><summary class="mini">Ver cómo se ve en el portal</summary><img class="foto-mini" id="imgPreg" alt="Formulario del portal"></details>` : ""}
      ${campos}
      <button class="btn prim full" data-responder>Enviar</button></div>`;
}

let firmaHoja = "";
// Lo escrito en la hoja (código, respuestas, correcciones) sobrevive a un redibujado
function guardarEscrito() {
  const o = {}; document.querySelectorAll("#capaHoja input, #capaHoja select, #capaHoja textarea")
    .forEach(i => { if (i.id && i.type !== "file") o[i.id] = i.value; });
  return { valores: o, foco: document.activeElement?.id || null, scroll: document.querySelector("#capaHoja .hoja")?.scrollTop || 0 };
}
function restaurarEscrito(g) {
  Object.entries(g.valores).forEach(([id, v]) => { const i = $(id); if (i && v !== "" && i.value !== v) i.value = v; });
  if (g.foco && $(g.foco)) $(g.foco).focus({ preventScroll: true });
  const h = document.querySelector("#capaHoja .hoja"); if (h) h.scrollTop = g.scroll;
}

async function pintarHoja() {
  const t = buscar(abierto);
  if (!t) { abierto = null; firmaHoja = ""; $("capaHoja").innerHTML = ""; return; }
  // Con varios trabajadores, otros tickets cambian a cada rato: si ESTE no cambió, no se toca la hoja
  const { vivo: _v, ...datosFijos } = t.datos || {};
  const firma = JSON.stringify([t.id, t.estado, t.mensaje, vivoActivo(t) ? "vivo" : t.captcha_pedido, t.captcha_path, t.captcha_audio_path,
    t.captcha_opciones, t.pregunta, t.falta_codigo, datosFijos, vivoActivo(t) ? _v?.botones : _v?.estado, t.total, t.uso_cfdi, t.tomado_por, t.vence, t._borrador,
    facturas.filter(f => f.ticket_id === t.id).map(f => f.id)]);
  if (firma === firmaHoja && $("capaHoja").innerHTML) return;
  const mismoTicket = firmaHoja.startsWith(JSON.stringify([t.id]).slice(0, -1));
  const escrito = mismoTicket ? guardarEscrito() : null;
  firmaHoja = firma;
  const e = enCelular(t) ? { t: "Factúralo tú", c: "p-warn" } : t.datos?.sin_factura ? SIN_FACTURA : ESTADOS[t.estado], d = t.datos || {};
  const fs = facturas.filter(f => f.ticket_id === t.id);
  const fila = (k, v) => v == null || v === "" ? "" : `<dt>${k}</dt><dd>${esc(v)}</dd>`;
  let accion = "";
  if (ocultarCodigo(t) && (t.captcha_pedido || t.falta_codigo))
    accion = `<div class="caja"><p>Estamos generando tu factura. Te avisamos en cuanto esté lista.</p></div>`;
  else if (vivoActivo(t)) accion = cajaVivo(t);
  else if (t.falta_codigo && t.estado === "requiere_usuario" && t.datos?.vivo) accion = `
    <div class="caja aviso"><p><b>El portal pide una verificación de seguridad.</b></p>
      <p class="mini">Toca el botón cuando puedas: abrimos el portal y en unos segundos ves la pantalla aquí para resolverla. Tendrás unos 5 minutos.</p>
      <button class="btn prim full" data-resolver>Resolver verificación</button></div>`;
  else if (t.captcha_pedido) accion = `
    <div class="caja aviso"><p><b>El portal pide un código de seguridad.</b> Ya llenamos todo lo demás; escribe lo que ves en la imagen.</p>
      ${t.mensaje && /no coincidió|imagen nueva|audio/.test(t.mensaje) ? `<p class="mini"><b>${esc(t.mensaje)}</b></p>` : ""}
      <img class="captcha-img" id="imgCap" alt="Código de seguridad">
      ${t.captcha_audio_path ? `<audio id="audCap" controls preload="auto" style="width:100%"></audio>` : ""}
      <div class="dos">
        <button class="btn full" data-captcha-accion="otra">No se entiende: otra imagen</button>
        ${t.captcha_opciones?.audio ? `<button class="btn full" data-captcha-accion="audio">🔊 Escuchar el código</button>` : ""}
      </div>
      <label class="campo" for="hCap">Código<input class="mono" id="hCap" type="text" autocomplete="off" autocapitalize="characters"></label>
      <button class="btn prim full" data-captcha>Enviar código</button></div>`;
  else if (t.datos?.sin_factura) accion = `<div class="caja aviso"><p>${esc(t.datos.sin_factura.mensaje || t.mensaje || "")}</p></div>`;
  else if (t.pregunta) accion = formPregunta(t);
  else if (t.falta_codigo && t.estado === "requiere_usuario") accion = `
    <div class="caja aviso"><p><b>El portal pide un código de seguridad.</b></p>
      <p class="mini">Toca el botón cuando puedas escribirlo: abrimos el portal y en unos segundos te mostramos la imagen. Tendrás unos 3 minutos.</p>
      <button class="btn prim full" data-resolver>Resolver código</button></div>`;
  else if (t.falta_codigo && t.estado === "en_cola") accion = `<div class="caja"><p>Abriendo el portal… en unos segundos aparece el código.</p></div>`;
  else if (t.datos?.duplicado_de) accion = `<div class="caja aviso"><p><b>${esc(t.mensaje || "Este ticket ya está facturado.")}</b></p>
      <div class="dos"><button class="btn prim" data-abrir="${esc(t.datos.duplicado_de)}">Ver la factura</button>
      <button class="btn" data-borrar>Borrar este</button></div></div>`;
  else if (enCelular(t)) accion = cajaCelular(t);
  else if (t.datos?.sin_factura) accion = `<div class="caja aviso"><p>${esc(t.datos.sin_factura.mensaje || t.mensaje || "")}</p></div>`;
  else if (t.estado === "leido" || t.estado === "rechazado") accion = formCorregir(t);
  else if (t.estado === "listo") accion = `<div class="caja bien"><p><b>El portal ya reconoció tu ticket.</b> Revisa que el total sea correcto y factura.</p>
      <button class="btn prim full" data-autorizar>Facturar</button></div>`;
  else if (t.estado === "manual" || t.estado === "error") accion = `<div class="caja"><p>Estamos generando tu factura. Te avisamos en cuanto esté lista.</p></div>`;
  else if (t.estado === "subido") accion = `<div class="caja"><p>Leyendo tu ticket… Te avisamos aquí cuando la factura esté lista.</p></div>`;
  if (!fs.length && !t.datos?.duplicado_de && ["manual", "error", "rechazado", "listo", "leido", "vencido"].includes(t.estado) && !t.captcha_pedido)
    accion += `<div class="caja"><p class="mini">¿Ya te llegó la factura por correo? Súbela y la guardamos aquí.</p>
      <label class="btn full" for="inAdj">Subir factura (PDF o XML)
        <input id="inAdj" type="file" accept=".pdf,.xml,application/pdf,text/xml,application/xml" multiple hidden></label></div>`;
  if (t.estado === "facturado" && !fs.length)
    accion += `<div class="caja aviso"><p><b>Factura emitida.</b> El portal no entregó los archivos: revisa tu correo, ahí te llegaron el PDF y el XML.</p></div>`;
  for (const f of fs) accion += `<div class="caja bien"><span class="etq">Factura ${esc((f.serie || "") + (f.folio || ""))}</span>
      <span class="uuid">${esc(f.uuid_sat)}</span>
      <div class="descargas"><a class="btn" data-bajar="${f.pdf_path || ""}" href="#">PDF</a>${f.xml_path ? `<a class="btn" data-bajar="${f.xml_path}" href="#">XML</a>` : ""}</div></div>`;

  $("capaHoja").innerHTML = `
    <div class="velo" data-cerrar></div>
    <section class="hoja" role="dialog" aria-modal="true" aria-label="Detalle del ticket">
      <div class="in">
        <div class="asa"></div>
        <div class="hoja-top">
          <div><h2>${esc(nombreComercio(t))}</h2><div style="margin-top:6px;display:flex;gap:8px;flex-wrap:wrap;align-items:center"><span class="pill ${e.c}">${e.t}</span>${venceDe(t)}</div></div>
          <button class="cerrar" data-cerrar aria-label="Cerrar">✕</button>
        </div>
        ${accion}
        <div class="papel"><dl>
          ${Object.entries(d).filter(([k, v]) => !["comercio", "total", "rfc_emisor", "capturado_por", "nota", "faltan", "lector", "portal", "texto", "candidatos", "numeros", "lectura_conflictos", "lectura_faltan",
              ...OCULTOS].includes(k) && (v == null || typeof v !== "object")).map(([k, v]) =>
              k === "forma_pago_sat" ? fila("pago", (FORMAS_PAGO.find(f => f[0] === v) || [, v])[1])
              : fila(ETIQUETAS[k] || k.replace(/_/g, " "), v)).join("")}
          ${fila("uso", t.uso_cfdi)}${fila("nota", d.nota)}
        </dl><div class="total"><span>TOTAL</span><span>${pesos(t.total ?? d.total)}</span></div></div>
        <img class="foto-mini" id="imgTicket" alt="Foto del ticket">
        ${["subido", "leido", "en_cola", "listo", "requiere_usuario", "rechazado", "manual", "error", "vencido"].includes(t.estado)
          && !t.tomado_por && !fs.length ? `<button class="btn peligro full" data-borrar>Borrar ticket</button>` : ""}
      </div>
    </section>`;
  if (escrito) restaurarEscrito(escrito);
  const foto = await urlFirmada(t.foto_path);
  if (foto && $("imgTicket")) {
    if (/\.pdf$/i.test(t.foto_path || "")) $("imgTicket").outerHTML = `<a class="btn full" href="${foto}" target="_blank" rel="noopener">Ver ticket (PDF)</a>`;
    else $("imgTicket").src = foto;
  }
  if (vivoActivo(t)) iniciarVivo(t);
  else if (t.captcha_pedido) {
    const c = await urlFirmada(t.captcha_path); if (c && $("imgCap") && $("imgCap").src !== c) $("imgCap").src = c;
    if (t.captcha_audio_path && $("audCap")) { const a = await urlFirmada(t.captcha_audio_path); if (a) $("audCap").src = a; }
  }
  if (t.pregunta?.captura && $("imgPreg")) { const c = await urlFirmada(t.pregunta.captura, { cache: false }); if (c) $("imgPreg").src = c; }
}

/* ------------------------------------------------------------------ verificación en vivo (cualquier captcha)
   El bot se pausa con el navegador abierto y sube cada segundo su pantalla. Lo que la persona toca o escribe aquí
   se manda al bot (enviar_evento_vivo) y él lo hace en la página. Los botones salen solo si sirven en esa pantalla. */
const vivoActivo = t => t.datos?.vivo?.estado === "activo" && !!t.captcha_pedido;
let vivoReloj = null, vivoZoom = false, vivoN = -1;

function cajaVivo(t) {
  const b = t.datos.vivo.botones || [];
  return `<div class="caja aviso"><p><b>${esc(nombreComercio(t))} pide una verificación.</b> Resuélvela tocando la pantalla del portal.</p>
    <div class="vivo-marco" id="vivoMarco" style="overflow:auto;max-height:70vh;touch-action:${vivoZoom ? "auto" : "manipulation"}">
      <img id="imgVivo" alt="Pantalla del portal" style="display:block;width:${vivoZoom ? "250%" : "100%"};max-width:none;cursor:crosshair"></div>
    <p class="mini" id="vivoEstado">Conectando con el portal…</p>
    ${b.includes("teclado") ? `<div class="dos"><input class="mono" id="vivoTexto" type="text" autocomplete="off" placeholder="Escribe aquí">
      <button class="btn" data-vivo="enviar">Enviar</button></div>
      <div class="dos"><button class="btn chico" data-vivo="borrar">⌫ Borrar</button><button class="btn chico" data-vivo="enter">↵ Enter</button></div>` : ""}
    <div class="dos">
      ${b.includes("cambiar") ? `<button class="btn" data-vivo="cambiar">Cambiar captcha</button>` : ""}
      ${b.includes("acercar") ? `<button class="btn" data-vivo="acercar">${vivoZoom ? "Alejar" : "Acercar"}</button>` : ""}
      ${b.includes("desplazar") ? `<button class="btn chico" data-vivo="arriba">▲</button><button class="btn chico" data-vivo="abajo">▼</button>` : ""}
      ${b.includes("listo") ? `<button class="btn prim" data-vivo="listo">Listo</button>` : ""}
    </div>
    <button class="btn full" data-vivo="no_se_puede">No se puede</button></div>`;
}

async function eventoVivo(t, ev) {
  const r = await sb.rpc("enviar_evento_vivo", { p_id: t.id, p_evento: ev });
  if (r.error || !r.data) toast(r.error ? "No se pudo: " + r.error.message : "La verificación ya terminó.");
  return !!r.data;
}

// Punto donde tocaste, para que se vea al instante aunque la pantalla del portal tarde un momento
function marcaToque(e) {
  const m = $("vivoMarco"); if (!m) return;
  const r = m.getBoundingClientRect(), p = document.createElement("span");
  p.style.cssText = `position:absolute;left:${e.clientX - r.left + m.scrollLeft - 12}px;top:${e.clientY - r.top + m.scrollTop - 12}px;`
    + "width:24px;height:24px;border-radius:50%;background:rgba(46,107,94,.45);border:2px solid #2e6b5e;pointer-events:none";
  m.style.position = "relative"; m.appendChild(p); setTimeout(() => p.remove(), 1500);
}

function iniciarVivo(t) {
  clearInterval(vivoReloj); vivoN = -1;
  const img = $("imgVivo"); if (!img) return;
  // Toque = clic; arrastre (>15 px) = arrastrar la pieza. Coordenadas en la pantalla del bot.
  let ini = null;
  const aBot = e => { const r = img.getBoundingClientRect(), v = buscar(t.id)?.datos?.vivo || t.datos.vivo;
    return { x: Math.round((e.clientX - r.left) / r.width * v.ancho), y: Math.round((e.clientY - r.top) / r.height * v.alto) }; };
  img.addEventListener("pointerdown", e => { ini = { ...aBot(e), cx: e.clientX, cy: e.clientY }; });
  img.addEventListener("pointerup", e => {
    if (!ini) return; const fin = aBot(e), lejos = Math.hypot(e.clientX - ini.cx, e.clientY - ini.cy) > 15;
    eventoVivo(t, lejos ? { tipo: "arrastrar", x: ini.x, y: ini.y, x2: fin.x, y2: fin.y } : { tipo: "clic", x: fin.x, y: fin.y });
    if ($("vivoEstado")) $("vivoEstado").textContent = "Enviado al portal…";
    marcaToque(e);
    ini = null;
  });
  const vuelta = async () => {
    if (abierto !== t.id || !$("imgVivo")) return clearInterval(vivoReloj);
    const { data } = await sb.from("tickets").select("id,estado,mensaje,datos,captcha_pedido,falta_codigo").eq("id", t.id).maybeSingle();
    if (!data) return;
    const local = buscar(t.id); if (local) Object.assign(local, data);
    if (!vivoActivo(data)) { clearInterval(vivoReloj); return pintarHoja(); }
    if (JSON.stringify(data.datos.vivo.botones) !== JSON.stringify(t.datos.vivo.botones)) { t.datos = data.datos; return pintarHoja(); }
    if (data.datos.vivo.n !== vivoN) {
      vivoN = data.datos.vivo.n;
      const u = await urlFirmada(data.datos.vivo.ruta, { cache: false });
      if (u && $("imgVivo")) { const pre = new Image(); pre.onload = () => { if ($("imgVivo")) $("imgVivo").src = pre.src; }; pre.src = u + "&n=" + vivoN; }
      if ($("vivoEstado")) $("vivoEstado").textContent = "En vivo · toca la pantalla como si estuvieras en el portal";
    }
    if (vivoZoom && $("vivoMarco") && !$("vivoMarco").dataset.centrado) {
      const v = data.datos.vivo, m = $("vivoMarco"), im = $("imgVivo"), k = im.clientWidth / v.ancho;
      m.scrollLeft = (v.caja.x - (v.x0 || 0) + v.caja.width / 2) * k - m.clientWidth / 2;
      m.scrollTop = (v.caja.y - (v.y0 || 0) + v.caja.height / 2) * k - m.clientHeight / 2;
      m.dataset.centrado = "1";
    }
  };
  vuelta(); vivoReloj = setInterval(vuelta, 400);
}

/* ------------------------------------------------------------------ foto: se reduce antes de subir */
// Límite por área (~6 MP), no por lado: un ticket largo conserva su ancho y el código de barras se puede leer
async function reducir(file, area = 6e6, calidad = 0.85) {
  const img = await createImageBitmap(file);
  const k = Math.min(1, Math.sqrt(area / (img.width * img.height)));
  const cv = document.createElement("canvas"); cv.width = Math.round(img.width * k); cv.height = Math.round(img.height * k);
  cv.getContext("2d").drawImage(img, 0, 0, cv.width, cv.height);
  return await new Promise(r => cv.toBlob(r, "image/jpeg", calidad));
}

/* ------------------------------------------------------------------ facturar desde el celular del cliente */
// Portales con firewall anti-bots (Autopista Chamapa, La Comer, Farmacias Guadalajara…) rechazan al servidor pero
// abren normal en el navegador de una persona. El bot deja el ticket en datos.en_celular: la app abre el portal en un
// navegador DENTRO de la app (plugin InAppBrowser), lo llena con el guion y el cliente toca «Facturar».
const OCULTOS = ["aviso_operador", "reintentos_portal", "doctor_pr", "doctor_reintentado", "intento_emitir", "corregido_por_doctor", "doctor_pedido", "en_celular", "escaner", "intentos_ia", "revision_pedida", "doctor_sesion", "nota_portal",
                 "facturado_en", "facturado_como", "facturado_por", "foto_nitidez", "respuestas", "adjuntos",
                 // control interno del bot: el cliente no debe verlo
                 "bloqueo_antibot", "aviso_bloqueo", "doctor_verifica", "relectura_hecha", "relectura_antes", "reintentos_recientes", "revisiones",
                 "revision_fallo", "factura_enviada", "por_correo", "comercio_clave", "duplicado_de", "total_leido", "correo_facturacion", "recuperar_xml", "recuperar_n", "reintento_corto", "rescatado", "receta_nueva"];
const enCelular = t => !!t.datos?.en_celular && ["requiere_usuario", "manual", "error"].includes(t.estado);

function cajaCelular(t) {
  const ec = t.datos.en_celular, auto = !!ec.guion && esNativa() && !!window.cordova?.InAppBrowser;
  const filas = (ec.copiar || []).map(([k, v]) =>
    `<dt>${esc(k)}</dt><dd><button class="btn chico" data-copiar="${esc(v)}">${esc(v)}</button></dd>`).join("");
  return `<div class="caja aviso"><p><b>Este portal solo deja facturar desde tu celular.</b></p>
    <p class="mini">${auto && ec.guion.parcial ? "Lo abrimos aquí y llenamos la primera pantalla. Tú tocas el botón y completas lo que siga."
      : auto ? "Lo abrimos aquí y llenamos todo por ti. Tú revisas y tocas «Facturar»."
      : esNativa() && window.cordova?.InAppBrowser
        ? "Se abre aquí mismo. Si pide «No soy un robot», márcalo tú. Para llenar: toca un campo y luego el dato en la barra de abajo."
        : "Ábrelo y captura estos datos (toca uno para copiarlo)."}</p>
    <button class="btn prim full" data-celular>${auto ? "Facturar desde mi celular" : "Abrir el portal"}</button>
    ${auto ? `<details><summary class="mini">Ver los datos</summary><dl>${filas}</dl></details>` : `<dl>${filas}</dl>`}
    <button class="btn full" data-ya-facture>Ya la facturé</button></div>`;
}

async function marcarFacturadoCelular(t, como) {
  const r = await sb.rpc("facturado_en_celular", { p_id: t.id, p_como: como });
  if (r.error || r.data !== "facturado") return toast(r.error ? "No se pudo marcar: " + r.error.message : "Este ticket ya no se puede marcar.");
  t.estado = "facturado"; pintar(); pintarHoja();
  toast("¡Listo! Factura generada. El PDF y el XML te llegan al correo.");
}

function facturarEnCelular(t) {
  const ec = t.datos.en_celular, G = ec.guion, IAB = window.cordova?.InAppBrowser;
  if (!esNativa() || !IAB) { window.open(ec.portal, "_blank", "noopener"); return; }
  const ref = IAB.open(ec.portal, "_blank",
    "location=yes,hidenavigationbuttons=no,closebuttoncaption=Cerrar,toolbarposition=top,clearcache=no");
  let desde = 0, listo = false;
  const inyectar = () => {
    // Texto seguro dentro de un <script>: los datos van como JSON, nunca como código
    const json = v => JSON.stringify(v).replace(/</g, "\\u003c").replace(/[\u2028\u2029]/g, "");
    if (ec.copiar?.length) ref.executeScript({ code: `(${barraPortal.toString()})(${json(ec.copiar)});` });
    if (G) ref.executeScript({ code: `(${llenadorPortal.toString()})(${json(G)}, ${desde});` });
  };
  ref.addEventListener("loadstop", inyectar);
  const reloj = setInterval(() => {
    if (!G || listo) return;
    ref.executeScript({ code: "JSON.stringify(window.__fx || null)" }, async r => {
      let fx = null; try { fx = JSON.parse(r?.[0] || "null"); } catch {}
      if (!fx) return;
      desde = fx.i;
      if (fx.estado === "facturado" && !listo) {
        listo = true; clearInterval(reloj);
        await marcarFacturadoCelular(t, "auto");
        setTimeout(() => ref.close(), 2500);
      }
    });
  }, 1000);
  ref.addEventListener("exit", () => {
    clearInterval(reloj);
    if (!listo) toast("Si el portal dijo «Factura generada», toca «Ya la facturé».");
  });
}

/* Se inyecta EN EL PORTAL (navegador dentro de la app): debe ser autocontenida, se pasa como texto.
   Ejecuta el guion paso a paso, se detiene en el botón final (lo resalta) y vigila el mensaje de éxito.
   Estado en window.__fx = { i, estado: trabajando | listo_para_facturar | facturado | error_portal | atorado, msg }. */
function llenadorPortal(G, desde) {
  if (window.__fx && window.__fx.corriendo) return;
  const fx = window.__fx = { i: desde || 0, estado: "trabajando", msg: "", corriendo: true };
  const pausa = ms => new Promise(r => setTimeout(r, ms));
  const norm = s => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/\s+/g, " ").trim().toLowerCase();
  const visible = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                          return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none"; };
  const texto = () => norm(document.body ? document.body.innerText : "");
  const cuenta = (t, w) => t.split(norm(w)).length - 1;
  const base = texto();
  const errorNuevo = () => { const t = texto(); return (G.errores || []).find(w => cuenta(t, w) > cuenta(base, w)); };
  const etiqueta = el => norm(el.innerText || el.value || el.getAttribute("aria-label") || "");
  function boton(txt, dentro, ultimo) {
    const raices = dentro ? [...document.querySelectorAll(dentro)].filter(visible) : [document];
    let c = [];
    raices.forEach(r => c.push(...r.querySelectorAll("button, a, [role=button], input[type=submit], input[type=button]")));
    c = c.filter(el => visible(el) && !el.disabled);
    const t = norm(txt);
    let hit = c.filter(el => etiqueta(el) === t);
    if (!hit.length) hit = c.filter(el => (" " + etiqueta(el) + " ").includes(" " + t + " ") || etiqueta(el).includes(t));
    if (!hit.length && txt === "×") hit = c.filter(el => /close|cerrar/i.test(el.getAttribute("aria-label") || "") || el.classList.contains("close"));
    return hit.length ? hit[ultimo ? hit.length - 1 : 0] : null;
  }
  function descriptor(el) {
    const p = [el.getAttribute("aria-label"), el.placeholder, el.name, el.id, el.getAttribute("formcontrolname")];
    if (el.labels) for (const l of el.labels) p.push(l.innerText);
    (el.getAttribute("aria-labelledby") || "").split(" ").forEach(id => { const x = id && document.getElementById(id); if (x) p.push(x.innerText); });
    const ff = el.closest("mat-form-field, .mat-form-field, .mat-mdc-form-field, .form-group, .form-floating, .input-group");
    if (ff) { const l = ff.querySelector("label, mat-label"); if (l) p.push(l.innerText); }
    return norm(p.filter(Boolean).join(" | "));
  }
  function campo(nombre, tipo, indice) {
    const sel = tipo === "select" ? "select" : "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]), textarea";
    const els = [...document.querySelectorAll(sel)].filter(visible);
    const t = norm(nombre);
    const hit = els.find(el => descriptor(el).split(" | ").some(d => d === t || d.replace(/\s*\*$/, "") === t))
             || els.find(el => descriptor(el).includes(t));
    return hit || (indice != null ? els[indice] || null : null);
  }
  function poner(el, v) {
    el.focus();
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, v);
    ["input", "change", "blur"].forEach(e => el.dispatchEvent(new Event(e, { bubbles: true })));
    return norm(el.value) !== "";
  }
  function elegir(el, v) {
    const t = norm(v), ops = [...el.options].filter(o => o.value !== "" && o.value !== "null");
    const o = ops.find(o => norm(o.text) === t || o.value === v) || ops.find(o => norm(o.text).startsWith(t))
           || ops.find(o => norm(o.text).includes(t));
    if (!o) return false;
    el.value = o.value;
    ["input", "change"].forEach(e => el.dispatchEvent(new Event(e, { bubbles: true })));
    return true;
  }
  function aviso(msg) {
    let a = document.getElementById("__fxAviso");
    if (!a) { a = document.createElement("div"); a.id = "__fxAviso";
      a.style.cssText = "position:fixed;left:8px;right:8px;top:8px;z-index:2147483647;background:#1f2937;color:#fff;" +
        "padding:12px 14px;border-radius:12px;font:600 15px/1.35 -apple-system,system-ui,sans-serif;box-shadow:0 6px 24px #0006";
      document.body.appendChild(a); }
    a.textContent = msg;
  }
  async function paso(p) {
    if (p.accion === "clic") { const b = boton(p.texto, p.dentro, p.ultimo); if (!b) return false; b.scrollIntoView({ block: "center" }); b.click(); return true; }
    if (p.accion === "llenar") { const el = campo(p.campo, "input", p.indice); return !!el && poner(el, p.valor); }
    if (p.accion === "seleccionar") { const el = campo(p.campo, "select", p.indice); return !!el && elegir(el, p.valor); }
    if (p.accion === "esperar") return p.campo ? !!campo(p.campo, "input") : texto().includes(norm(p.texto));
    if (p.accion === "alto") {
      const b = boton(p.texto, p.dentro, p.ultimo); if (!b) return false;
      b.scrollIntoView({ block: "center" });
      b.addEventListener("click", () => document.getElementById("__fxAviso")?.remove());   // ya no tape lo que sigue
      b.style.outline = "4px solid #f59e0b"; b.style.outlineOffset = "3px"; b.style.boxShadow = "0 0 0 10px #f59e0b55";
      aviso("Ya llenamos todo. Revisa los datos y toca «" + p.texto + "».");
      return true;
    }
    return true;
  }
  function vigilar() {
    const v = setInterval(() => {
      const t = texto();
      if ((G.exito || []).some(w => t.includes(norm(w)))) { fx.estado = "facturado"; aviso("¡Factura generada! Ya la marcamos en tu app."); clearInterval(v); }
      const e = errorNuevo(); if (e && fx.estado !== "facturado") { fx.estado = "error_portal"; fx.msg = e; }
    }, 800);
  }
  (async () => {
    try {
      if (G.pasos.slice(fx.i).some(p => p.accion !== "alto")) aviso("Llenando el portal por ti… no toques nada todavía.");
      for (; fx.i < G.pasos.length; fx.i++) {
        const p = G.pasos[fx.i], hasta = Date.now() + (p.espera || 15) * 1000;
        let hecho = false;
        let e = null;
        while (!hecho && Date.now() < hasta) {
          hecho = await paso(p);
          if (!hecho) { e = errorNuevo(); if (e) break; await pausa(400); }
        }
        if (e) { fx.estado = "error_portal"; fx.msg = e; aviso("El portal dice: «" + e + "». Revisa los datos."); vigilar(); return; }
        // Guion parcial, en una pantalla que todavía no conocemos: la completa la persona
        if (!hecho && G.parcial && p.accion === "alto") { fx.estado = "listo_para_facturar"; vigilar(); return; }
        if (!hecho && !p.opcional) { fx.estado = "atorado"; fx.msg = "no encontramos «" + (p.campo || p.texto) + "»";
          aviso("No pudimos llenar «" + (p.campo || p.texto) + "». Complétalo tú y toca «Facturar»."); vigilar(); return; }
        if (p.accion === "alto") { fx.estado = "listo_para_facturar"; vigilar(); return; }
        await pausa(p.accion === "clic" ? 1000 : 300);
        e = errorNuevo();
        if (e) { fx.estado = "error_portal"; fx.msg = e; aviso("El portal dice: «" + e + "». Revisa los datos."); vigilar(); return; }
      }
      fx.estado = "listo_para_facturar"; vigilar();
    } catch (e) { fx.estado = "atorado"; fx.msg = String(e).slice(0, 200); vigilar(); }
    finally { fx.corriendo = false; }
  })();
}

/* Se inyecta EN EL PORTAL (navegador dentro de la app): autocontenida, se pasa como texto. Barra con los datos del
   ticket: la persona toca un campo, toca el dato y se llena, sin copiar y pegar. Sirve en cualquier portal, sin
   conocerlo. La verificación («No soy un robot») y el botón final siempre los toca la persona. */
function barraPortal(datos) {
  if (window.__fxBarra) return;
  window.__fxBarra = true;
  const ES_CAMPO = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]):not([type=file]), textarea, select";
  const norm = s => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/\s+/g, " ").trim().toLowerCase();
  let campo = null;
  document.addEventListener("focusin", e => { if (e.target.matches?.(ES_CAMPO)) { campo = e.target; pista(""); } }, true);

  // La fecha viene AAAA-MM-DD; cada portal la pide a su modo
  function comoLaPide(el, v) {
    const f = /^(\d{4})-(\d\d)-(\d\d)$/.exec(v);
    if (!f || el.type === "date") return v;
    const p = norm(el.placeholder || el.getAttribute("aria-label"));
    if (/^(yyyy|aaaa)/.test(p)) return p.includes("/") ? v.replace(/-/g, "/") : v;
    if (/^mm/.test(p)) return `${f[2]}/${f[3]}/${f[1]}`;
    return p.includes("dd-mm") ? `${f[3]}-${f[2]}-${f[1]}` : `${f[3]}/${f[2]}/${f[1]}`;
  }
  function llenar(el, v) {
    if (el.tagName === "SELECT") {
      const t = norm(v), ops = [...el.options].filter(o => o.value !== "");
      const o = ops.find(o => o.value === v || norm(o.text) === t) || ops.find(o => norm(o.text).startsWith(t)) || ops.find(o => norm(o.text).includes(t));
      if (!o) return false;
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(el, o.value);
      ["input", "change"].forEach(e => el.dispatchEvent(new Event(e, { bubbles: true })));
      return true;
    }
    if (el.readOnly || el.disabled) return false;
    const x = comoLaPide(el, v), proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, x);
    ["input", "change"].forEach(e => el.dispatchEvent(new Event(e, { bubbles: true })));
    return norm(el.value) !== "";
  }

  const caja = document.createElement("div"), sombra = caja.attachShadow({ mode: "closed" });   // sin mezclar estilos con el portal
  caja.id = "__fxBarra";
  caja.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:2147483646";
  const el = (tag, css, txt) => { const x = document.createElement(tag); x.style.cssText = css; if (txt != null) x.textContent = txt; return x; };
  const F = "font:600 14px/1.25 -apple-system,system-ui,sans-serif;";
  const panel = el("div", F + "background:#0f172a;color:#fff;padding:10px 12px calc(10px + env(safe-area-inset-bottom));box-shadow:0 -6px 24px #0006");
  const alto = el("div", "display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px");
  const guia = el("div", "font-weight:500;font-size:13px;color:#cbd5e1", "");
  const plegar = el("button", F + "background:#334155;color:#fff;border:0;border-radius:8px;padding:8px 12px;flex:none", "Ocultar");
  const lista = el("div", "display:flex;gap:8px;overflow-x:auto;-webkit-overflow-scrolling:touch;padding-bottom:2px");
  const NORMAL = "Toca un campo del portal y luego el dato.";
  let reloj = 0;
  function pista(t) { clearTimeout(reloj); guia.textContent = t || NORMAL; if (t) reloj = setTimeout(() => { guia.textContent = NORMAL; }, 4000); }
  plegar.addEventListener("click", () => { const v = lista.style.display !== "none"; lista.style.display = v ? "none" : "flex"; plegar.textContent = v ? "Mis datos" : "Ocultar"; });
  for (const [k, v] of datos) {
    const b = el("button", F + "background:#fff;color:#0f172a;border:0;border-radius:10px;padding:8px 12px;text-align:left;flex:none;max-width:240px");
    b.append(el("div", "font-size:11px;font-weight:500;color:#475569", k), el("div", "white-space:nowrap;overflow:hidden;text-overflow:ellipsis", v));
    // Sin esto el campo pierde el foco (y se cierra el teclado) al tocar la barra
    b.addEventListener("mousedown", e => e.preventDefault());
    b.addEventListener("click", () => {
      if (!campo || !campo.isConnected) { navigator.clipboard?.writeText(v).then(() => pista("Copiado. Toca el campo y pégalo."), () => pista("Primero toca el campo donde va.")); return; }
      if (llenar(campo, v)) { b.style.background = "#bbf7d0"; pista(`${k}: listo.`); }
      else { navigator.clipboard?.writeText(v).catch(() => {}); pista(`«${k}» no se pudo poner ahí. Escógelo a mano.`); }
    });
    lista.appendChild(b);
  }
  pista("");
  alto.append(guia, plegar); panel.append(alto, lista); sombra.appendChild(panel);
  // El teclado del iPhone tapa lo que está pegado abajo: la barra sube con él
  const vv = window.visualViewport;
  const acomodar = () => { if (vv) caja.style.bottom = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop)) + "px"; };
  if (vv) { vv.addEventListener("resize", acomodar); vv.addEventListener("scroll", acomodar); acomodar(); }
  const poner = () => { if (document.body && !caja.isConnected) document.body.appendChild(caja); };
  poner(); setInterval(poner, 1000);      // algunos portales rehacen toda la página
}

/* ------------------------------------------------------------------ app nativa (movil/: Capacitor) */
const esNativa = () => !!window.Capacitor?.isNativePlatform?.();

async function escanearNativo() {
  const ds = window.Capacitor?.Plugins?.DocumentScanner;
  if (!ds) throw new Error("falta el escáner del sistema");
  const r = await ds.scanDocument({ responseType: "base64", maxNumDocuments: 4, croppedImageQuality: 92,
                                    letUserAdjustCrop: true, scannerMode: "base" });
  if (r?.status === "cancel" || !r?.scannedImages?.length) return null;
  return Promise.all(r.scannedImages.map(async b64 => {
    const datos = b64.startsWith("data:") ? b64 : "data:image/jpeg;base64," + b64;
    return await (await fetch(datos)).blob();
  }));
}

/* ------------------------------------------------------------------ calidad de la foto (al momento, en el celular) */
// Nitidez: percentil 99.5 del laplaciano en la zona clara (el papel), con la foto a 800 px de lado mayor.
// Calibrado en Chromium con un ticket real (Palacio, 12/dic) desenfocado a propósito: nítida 284; 0.5 px 111;
// 0.75 px 58 (todavía legible); 1 px 36 (letra chica casi ilegible); 1.5 px 17. Umbral 40.
async function revisarFoto(file) {
  try {
    const img = await createImageBitmap(file);
    const problemas = [];
    if (Math.min(img.width, img.height) < 600) problemas.push("tiene poca resolución");
    const k = Math.min(1, 800 / Math.max(img.width, img.height));
    const w = Math.max(3, Math.round(img.width * k)), h = Math.max(3, Math.round(img.height * k));
    const cv = document.createElement("canvas"); cv.width = w; cv.height = h;
    const cx = cv.getContext("2d", { willReadFrequently: true }); cx.drawImage(img, 0, 0, w, h);
    const px = cx.getImageData(0, 0, w, h).data;
    const g = new Float32Array(w * h);
    let suma = 0;
    for (let i = 0; i < w * h; i++) { g[i] = 0.299 * px[4 * i] + 0.587 * px[4 * i + 1] + 0.114 * px[4 * i + 2]; suma += g[i]; }
    const lap = [], todo = [];
    for (let y = 1; y < h - 1; y++) for (let x = 1; x < w - 1; x++) {
      const i = y * w + x;
      const v = Math.abs(g[i - w] + g[i + w] + g[i - 1] + g[i + 1] - 4 * g[i]);
      todo.push(v); if (g[i] > 150) lap.push(v);
    }
    const base = lap.length > todo.length * 0.05 ? lap : todo;   // si casi no hay papel claro, toda la imagen
    base.sort((a, b) => a - b);
    const nitidez = base[Math.floor(base.length * 0.995)] || 0;
    if (nitidez < 40) problemas.push("se ve borrosa");
    if (suma / (w * h) < 60) problemas.push("está muy oscura");
    return { nitidez: Math.round(nitidez), problemas };
  } catch (_) {
    return { nitidez: null, problemas: [] };   // si el navegador no puede analizarla, no se estorba
  }
}

/* ------------------------------------------------------------------ acciones */
document.addEventListener("submit", async ev => {
  ev.preventDefault();
  const f = ev.target;
  if (f.id === "fLogin") {
    const correo = $("lCorreo").value.trim(), pass = $("lPass").value;
    const r = modoLogin === "crear"
      ? await sb.auth.signUp({ email: correo, password: pass, options: { emailRedirectTo: esNativa() ? "https://rafaob95.github.io/factura-app/" : location.origin + location.pathname } })
      : await sb.auth.signInWithPassword({ email: correo, password: pass });
    if (r.error) return toast(traducir(r.error.message));
    if (modoLogin === "crear" && !r.data.session) { modoLogin = "entrar"; pintar(); return toast("Te mandamos un correo para confirmar tu cuenta."); }
  }
  if (f.id === "fPerfil") {
    const v = id => $(id).value.trim();
    const rfc = v("pRfc").toUpperCase();
    if (!/^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$/.test(rfc)) return toast("El RFC no tiene un formato válido.");
    if (!/^\d{5}$/.test(v("pCp"))) return toast("El código postal debe tener 5 dígitos.");
    const datos = { user_id: usuario.id, rfc, nombre: v("pNom").toUpperCase(), nombres: v("pNombres").toUpperCase() || null,
      apellidos: v("pApellidos").toUpperCase() || null, cp: v("pCp"), regimen: v("pReg"), correo: v("pCor"),
      uso_cfdi: v("pUso"), uso_cfdi_modo: "fijo", predeterminado: true };
    const base = nuevoPerfil ? null : perfil;
    // Domicilio y otros datos que pidieron los portales: se conservan los que no están en el formulario
    const extra = { ...(base?.datos_extra || {}) };
    document.querySelectorAll("[data-extra]").forEach(i => { const x = i.value.trim(); if (x) extra[i.dataset.extra] = x; else delete extra[i.dataset.extra]; });
    datos.datos_extra = extra;
    if (!base && perfil) await sb.from("perfiles_fiscales").update({ predeterminado: false }).eq("id", perfil.id);   // solo uno en uso
    const r = base ? await sb.from("perfiles_fiscales").update(datos).eq("id", base.id).select().single()
                   : await sb.from("perfiles_fiscales").insert(datos).select().single();
    if (r.error) {
      if (!base && perfil) await sb.from("perfiles_fiscales").update({ predeterminado: true }).eq("id", perfil.id);
      return toast(/duplicate|unique/i.test(r.error.message) ? "Ese RFC ya está en tu cuenta." : "No se pudo guardar: " + r.error.message);
    }
    const eraNuevo = nuevoPerfil; nuevoPerfil = false;
    perfiles = [...perfiles.filter(x => x.id !== r.data.id).map(x => ({ ...x, predeterminado: false })), r.data];
    perfil = r.data; vista = "inicio"; pintar(); toast(eraNuevo ? "RFC agregado y en uso" : "Perfil guardado");
  }
  if (f.id === "fTicket") return enviarTicket();
});

// Prepara un archivo para subirlo: los PDF tal cual (máx. 10 MB), las fotos reducidas
async function prepararArchivo(f) {
  if (f.type === "application/pdf" || /\.pdf$/i.test(f.name)) {
    if (f.size > 10e6) throw new Error("pesa más de 10 MB");
    return { blob: f, pdf: true, nombre: f.name };
  }
  return { blob: await reducir(f), nombre: f.name };
}

async function crearTicket(archivo, datos, clave) {
  const id = uuid(), ruta = `${usuario.id}/${id}.${archivo.pdf ? "pdf" : "jpg"}`;
  const up = await sb.storage.from("tickets").upload(ruta, archivo.blob, { contentType: archivo.pdf ? "application/pdf" : "image/jpeg" });
  if (up.error) throw up.error;
  if (archivo.partes?.length > 1) {   // ticket largo: las demás partes, en orden (el bot las lee juntas)
    datos = { ...datos, fotos_extra: [] };
    for (const [i, q] of archivo.partes.slice(1).entries()) {
      const r2 = `${usuario.id}/${id}_p${i + 2}.jpg`;
      const u = await sb.storage.from("tickets").upload(r2, q.blob, { contentType: "image/jpeg" });
      if (u.error) throw u.error;
      datos.fotos_extra.push("tickets/" + r2);
    }
  }
  const r = await sb.from("tickets").insert({ id, user_id: usuario.id, perfil_id: perfil.id, foto_path: "tickets/" + ruta, datos,
    comercio_clave: clave || null, uso_cfdi: perfil.uso_cfdi }).select().single();
  if (r.error) throw r.error;
  return r.data;
}

// Varios tickets de una vez: cada archivo es un ticket y el bot los lee solo (sin datos a mano)
async function subirVarios(archivos) {
  if (!perfil) return toast("Primero llena tu perfil fiscal.");
  if (archivos.length > 20) { toast("Máximo 20 a la vez: subo los primeros 20."); archivos = archivos.slice(0, 20); }
  vista = "tickets"; abierto = null; pintar();
  let ok = 0; const fallas = [], dudosas = [];
  for (const [i, f] of archivos.entries()) {
    toast(`Subiendo ${i + 1} de ${archivos.length}…`);
    try {
      const datos = { capturado_por: "foto" };
      if (!/pdf/i.test(f.type) && !/\.pdf$/i.test(f.name)) {
        const q = await revisarFoto(f);
        if (q.nitidez != null) datos.foto_nitidez = q.nitidez;
        if (q.problemas.length) dudosas.push(f.name);
      }
      tickets.unshift(await crearTicket(await prepararArchivo(f), datos, null)); ok++; pintar();
    } catch (e) {
      fallas.push(`${f.name}: ${/un_ticket_usuario/.test(e.message) ? "ya lo habías subido" : e.message}`);
    }
  }
  toast((fallas.length ? `Subí ${ok} de ${archivos.length}. No se pudieron: ${fallas.join("; ")}`
                       : `Listo: ${ok} tickets enviados. Los leemos y facturamos solos.`)
        + (dudosas.length ? ` Ojo: ${dudosas.length === 1 ? "una foto se ve" : dudosas.length + " fotos se ven"} borrosa(s) u oscura(s) (${dudosas.join(", ")}); si el portal la rechaza, tómale otra.` : ""));
}

// Varias fotos elegidas: ¿son partes de un mismo ticket (largo) o tickets distintos?
let pendientes = null;
function preguntarVarias() {
  $("capaHoja").innerHTML = `
    <div class="velo" data-varias="cancelar"></div>
    <section class="hoja" role="dialog" aria-modal="true" aria-label="Varias fotos">
      <div class="in">
        <div class="asa"></div>
        <h2>Elegiste ${pendientes.length} fotos</h2>
        <button class="btn prim full" data-varias="uno">Son del mismo ticket (ticket largo)</button>
        <button class="btn full" data-varias="varios">Son ${pendientes.length} tickets distintos</button>
        <button class="btn full" data-varias="cancelar">Cancelar</button>
      </div>
    </section>`;
}
async function juntarFotos(fs) {
  const blobs = await Promise.all(fs.map(f => reducir(f)));
  const revisiones = await Promise.all(fs.map(f => revisarFoto(f)));
  const problemas = [...new Set(revisiones.flatMap(q => q.problemas.filter(x => !/resolución/.test(x))))];
  foto = { blob: blobs[0], url: URL.createObjectURL(blobs[0]),
           calidad: { nitidez: Math.min(...revisiones.map(q => q.nitidez ?? 999)), problemas },
           partes: blobs.map(b => ({ blob: b, url: URL.createObjectURL(b) })) };
  const g = leerFormTicket(); pintar(); restaurarFormTicket(g);
}

// Selector de RFC (arriba): cambia con cuál se facturan los tickets nuevos y qué se ve
function elegirPerfil() {
  $("capaHoja").innerHTML = `
    <div class="velo" data-cerrar-capa></div>
    <section class="hoja" role="dialog" aria-modal="true" aria-label="Elegir RFC"><div class="in">
      <div class="asa"></div><h2>¿A nombre de quién facturamos?</h2>
      <ul class="rfcs">${perfiles.map(x => `<li><button data-usar-perfil="${x.id}" aria-pressed="${x.id === perfil?.id}">
        <span class="ini">${esc(iniciales(x.nombres || x.nombre))}</span><span><b>${esc(x.nombre)}</b><span class="mono mini">${esc(x.rfc)}</span></span>
        ${x.id === perfil?.id ? `<span class="pill p-acc">En uso</span>` : ""}</button></li>`).join("")}</ul>
      <button class="btn full" data-nuevo-perfil>Agregar otro RFC</button>
    </div></section>`;
}
async function usarPerfil(id) {
  $("capaHoja").innerHTML = "";
  if (id === perfil?.id) return;
  const nuevo = perfiles.find(x => x.id === id); if (!nuevo) return;
  // Solo uno puede estar en uso: primero se apaga el actual
  const a = await sb.from("perfiles_fiscales").update({ predeterminado: false }).eq("id", perfil.id);
  const b = a.error ? a : await sb.from("perfiles_fiscales").update({ predeterminado: true }).eq("id", id);
  if (b.error) { await sb.from("perfiles_fiscales").update({ predeterminado: true }).eq("id", perfil.id); return toast("No se pudo cambiar de RFC."); }
  perfiles = perfiles.map(x => ({ ...x, predeterminado: x.id === id }));
  perfil = { ...nuevo, predeterminado: true }; pintar(); toast(`Facturando a nombre de ${nuevo.nombre}`);
}
// Recordatorio al pagar: una automatización de Atajos (iPhone) que abre la app al pagar con Apple Pay
function hojaRecordatorio() {
  const nativa = esNativa();
  $("capaHoja").innerHTML = `
    <div class="velo" data-cerrar-capa></div>
    <section class="hoja" role="dialog" aria-modal="true" aria-label="Recordatorio al pagar"><div class="in">
      <div class="asa"></div><h2>Recordatorio al pagar</h2>
      <p class="mini">Cada vez que pagues con Apple Pay, tu iPhone abre Factura para que subas el ticket. Se configura una vez en la app Atajos:</p>
      <ol class="pasos">
        <li>Abre <b>Atajos</b> → pestaña <b>Automatización</b> → <b>+</b>.</li>
        <li>Elige <b>Transacción</b> (Wallet), marca tus tarjetas y <b>Ejecutar inmediatamente</b>.</li>
        <li>Agrega la acción ${nativa ? "<b>Abrir app</b> → <b>Factura</b>" : `<b>Abrir URL</b> con <span class="mono">${esc(location.origin + location.pathname)}#foto</span>`}.</li>
        <li>Toca <b>Listo</b>. La próxima vez que pagues, se abre Factura lista para la foto.</li>
      </ol>
      <button class="btn prim full" data-cerrar-capa>Entendido</button>
    </div></section>`;
}

async function enviarTicket() {
  if (!foto) return toast("Falta la foto o el archivo del ticket.");
  const clave = $("tCom").value;
  const c = comercios.find(x => x.clave === clave);
  const datos = { capturado_por: c ? "usuario" : "foto" };
  if (foto.calidad?.nitidez != null) datos.foto_nitidez = foto.calidad.nitidez;
  if (foto.escaner) datos.escaner = foto.escaner;   // para afinar el escáner con tickets reales
  if ($("tPago").value) datos.forma_pago_sat = $("tPago").value;
  if (c) { datos.comercio = c.nombre; if (c.rfcs?.[0]) datos.rfc_emisor = c.rfcs[0]; }
  if ($("tFecha").value) datos.fecha = $("tFecha").value;
  if ($("tTotal").value) datos.total = Number($("tTotal").value);
  document.querySelectorAll("[data-campo]").forEach(i => { if (i.value.trim()) datos[i.dataset.campo] = i.value.trim(); });
  if ($("tNota").value.trim()) datos.nota = $("tNota").value.trim();
  const b = $("bEnviar"); b.disabled = true; b.textContent = "Enviando…";
  try {
    const nuevo = await crearTicket(foto, datos, c ? clave : null);
    tickets.unshift(nuevo); foto = null; vista = "tickets"; abierto = nuevo.id; pintar();
    toast("Ticket enviado");
  } catch (e) {
    toast(/un_ticket_usuario/.test(e.message) ? "Ese ticket ya lo habías subido." : "No se pudo enviar: " + e.message);
    b.disabled = false; b.textContent = "Enviar ticket";
  }
}

document.addEventListener("change", async ev => {
  if (ev.target.id === "pCsf" && ev.target.files[0]) {
    const f = ev.target.files[0]; ev.target.value = "";
    if (!(f.type === "application/pdf" || /\.pdf$/i.test(f.name))) return toast("Sube la constancia en PDF.");
    if (f.size > 10e6) return toast("El PDF pesa demasiado (máximo 10 MB).");
    if (!perfil?.id) return toast("Guarda tus datos primero.");
    toast("Subiendo…");
    const ruta = `${usuario.id}/constancia/${perfil.id}-${Date.now()}.pdf`;
    const up = await sb.storage.from("tickets").upload(ruta, f, { contentType: "application/pdf" });
    if (up.error) return toast("No se pudo subir: " + up.error.message);
    const extra = { ...(perfil.datos_extra || {}) }; delete extra.constancia_leida;
    const r = await sb.from("perfiles_fiscales").update({ constancia_path: "tickets/" + ruta, datos_extra: extra })
      .eq("id", perfil.id).select().single();
    if (r.error) return toast("No se pudo guardar: " + r.error.message);
    perfil = r.data; perfiles = perfiles.map(x => x.id === perfil.id ? perfil : x);
    pintar(); return toast("Constancia guardada; en un minuto llenamos tu domicilio");
  }
  if (ev.target.id === "inArchivo" && ev.target.files.length > 1) {
    const archivos = [...ev.target.files]; ev.target.value = "";
    const fotos = archivos.filter(f => !/pdf/i.test(f.type) && !/\.pdf$/i.test(f.name));
    if (fotos.length !== archivos.length || fotos.length > 4) return subirVarios(archivos);
    pendientes = fotos; return preguntarVarias();
  }
  if ((ev.target.id === "inFoto" || ev.target.id === "inArchivo") && ev.target.files[0]) {
    const f = ev.target.files[0];
    if (f.type === "application/pdf" || /\.pdf$/i.test(f.name)) {
      if (f.size > 10e6) return toast("El PDF pesa demasiado (máximo 10 MB).");
      foto = { blob: f, pdf: true, nombre: f.name };
    } else {
      const [blob, calidad] = await Promise.all([reducir(f), revisarFoto(f)]);
      foto = { blob, url: URL.createObjectURL(blob), calidad };
    }
    const guardado = leerFormTicket(); pintar(); restaurarFormTicket(guardado);
  }
  if (ev.target.id === "inAdj" && ev.target.files.length) return subirAdjuntos([...ev.target.files]);
  if (ev.target.id === "tCom") pintarCamposComercio();
  if (ev.target.id === "kCom") {   // otro comercio pide otros números: rehacer el formulario sin perder lo escrito
    const t = buscar(abierto); if (!t) return;
    const b = { comercio_clave: ev.target.value, fecha: $("kFecha").value, total: $("kTotal").value, forma_pago_sat: $("kPago").value };
    document.querySelectorAll("[data-corr]").forEach(i => b[i.dataset.corr] = i.value);
    t._borrador = b; pintarHoja();
  }
});
const leerFormTicket = () => { const o = {}; document.querySelectorAll("#fTicket input, #fTicket select, #fTicket textarea").forEach(i => o[i.id] = i.value); return o; };
const restaurarFormTicket = o => { if ($("tCom")) { $("tCom").value = o.tCom || ""; pintarCamposComercio(); }
  Object.entries(o).forEach(([k, v]) => { if ($(k) && v) $(k).value = v; });
  if (["tCom", "tFecha", "tTotal", "tPago"].some(k => o[k])) document.querySelector("#fTicket details")?.setAttribute("open", ""); };

document.addEventListener("click", async ev => {
  const el = ev.target.closest("button, a[data-bajar], [data-cerrar], [data-varias], [data-cerrar-capa]");
  if (!el) return;
  const t = abierto && buscar(abierto);
  if (el.dataset.ir) { vista = el.dataset.ir; filtro = null; abierto = null; nuevoPerfil = false; window.scrollTo(0, 0); return pintar(); }
  if (el.id === "chipPerfil") return elegirPerfil();
  if (el.dataset.usarPerfil) return usarPerfil(el.dataset.usarPerfil);
  if ("nuevoPerfil" in el.dataset) { nuevoPerfil = true; vista = "perfil"; $("capaHoja").innerHTML = ""; window.scrollTo(0, 0); return pintar(); }
  if ("cancelarPerfil" in el.dataset) { nuevoPerfil = false; return pintar(); }
  if ("sinRecordatorio" in el.dataset) { localStorage.setItem("sinRecordatorioPago", "1"); return pintar(); }
  if ("recordatorio" in el.dataset) return hojaRecordatorio();
  if ("cerrarCapa" in el.dataset) { $("capaHoja").innerHTML = ""; return; }
  if (el.dataset.modoLogin) { modoLogin = el.dataset.modoLogin; return pintar(); }
  if ("olvide" in el.dataset) {
    const correo = $("lCorreo").value.trim(); if (!correo) return toast("Escribe tu correo primero.");
    await sb.auth.resetPasswordForEmail(correo, { redirectTo: location.origin + location.pathname });
    return toast("Te mandamos un correo para cambiar tu contraseña.");
  }
  if (el.dataset.filtro !== undefined) { filtro = el.dataset.filtro && el.dataset.filtro !== filtro ? el.dataset.filtro : null; return pintar(); }
  if (el.dataset.abrir) { abierto = el.dataset.abrir; return pintarHoja(); }
  if (el.dataset.factura) {
    const id = el.dataset.factura.startsWith("t-") ? el.dataset.factura.slice(2) : facturas.find(x => x.id === el.dataset.factura)?.ticket_id;
    if (id) { abierto = id; return pintarHoja(); }
  }
  if (el.dataset.varias) {
    const fs = pendientes; pendientes = null; $("capaHoja").innerHTML = "";
    if (!fs || el.dataset.varias === "cancelar") return;
    return el.dataset.varias === "uno" ? juntarFotos(fs) : subirVarios(fs);
  }
  if ("cerrar" in el.dataset) { abierto = null; firmaHoja = ""; return pintar(); }
  if ("escanear" in el.dataset) {
    // App nativa: el escáner de documentos del sistema (VisionKit en iPhone, ML Kit en Android): foto completa
    // de la cámara, no un cuadro de video. Varias páginas en una sesión = partes de un ticket largo.
    if (esNativa()) {
      const r = await escanearNativo().catch(e => { toast("No se pudo abrir el escáner: " + (e?.message || e)); return null; });
      if (!r) return;
      const revisiones = await Promise.all(r.map(b => revisarFoto(b)));
      const problemas = [...new Set(revisiones.flatMap(q => q.problemas.filter(x => !(r.length > 1 && /resolución/.test(x)))))];
      foto = { blob: r[0], url: URL.createObjectURL(r[0]), escaneada: true,
               calidad: { nitidez: Math.min(...revisiones.map(q => q.nitidez ?? 999)), problemas },
               escaner: { nativo: true, partes: r.length },
               partes: r.length > 1 ? r.map(b => ({ blob: b, url: URL.createObjectURL(b) })) : null };
      const g = leerFormTicket(); pintar(); return restaurarFormTicket(g);
    }
    // Sin cámara dentro de la app: la del celular, en el mismo toque (iPhone no la abre después de esperar)
    if (!navigator.mediaDevices?.getUserMedia || !window.Escaner) return $("inFoto")?.click();
    const r = await Escaner.abrir().catch(() => ({ sistema: true }));
    if (!r) return;
    if (r.sistema) return $("inFoto")?.click();   // sin cámara en la app (o el usuario la prefiere): la del celular
    const blobs = r.partes || [r.blob];
    const revisiones = await Promise.all(blobs.map(b => revisarFoto(b)));
    // Ticket largo en partes: cada parte es angosta a propósito, así que "poca resolución" ya no aplica
    const problemas = [...new Set(revisiones.flatMap(q => q.problemas.filter(x => !(r.partes && /resolución/.test(x)))))];
    const calidad = { nitidez: Math.min(...revisiones.map(q => q.nitidez ?? 999)), problemas };
    foto = { blob: blobs[0], url: URL.createObjectURL(blobs[0]), calidad, escaneada: true,
             escaner: { camara: r.camara, partes: blobs.length, manual: !!r.manual },
             partes: r.partes ? blobs.map(b => ({ blob: b, url: URL.createObjectURL(b) })) : null };
    const g = leerFormTicket(); pintar(); return restaurarFormTicket(g);
  }
  if ("usarAsi" in el.dataset && foto) { foto.aceptada = true; const g = leerFormTicket(); pintar(); return restaurarFormTicket(g); }
  if ("otra" in el.dataset) { const g = leerFormTicket(); foto = null; pintar(); return restaurarFormTicket(g); }
  if (el.dataset.bajar !== undefined) {
    ev.preventDefault(); if (!el.dataset.bajar) return toast("Ese archivo no está disponible.");
    const u = await urlFirmada(el.dataset.bajar); if (u) window.open(u, "_blank"); return;
  }
  if ("confirmar" in el.dataset && t) return confirmarTicket(t);
  if ("autorizar" in el.dataset && t) {
    el.disabled = true;
    const r = await sb.rpc("autorizar_emision", { p_id: t.id });
    if (r.error) { el.disabled = false; return toast("No se pudo: " + r.error.message); }
    Object.assign(t, r.data); pintar(); return toast("Facturando…");
  }
  if (el.dataset.vivo && t) {
    const a = el.dataset.vivo;
    if (a === "acercar") { vivoZoom = !vivoZoom; firmaHoja = ""; return pintarHoja(); }
    if (a === "enviar") { const v = $("vivoTexto")?.value || ""; if (!v) return; if (await eventoVivo(t, { tipo: "texto", texto: v })) $("vivoTexto").value = ""; return; }
    if (a === "borrar") return eventoVivo(t, { tipo: "tecla", tecla: "Backspace" });
    if (a === "enter") return eventoVivo(t, { tipo: "tecla", tecla: "Enter" });
    if (a === "arriba" || a === "abajo") return eventoVivo(t, { tipo: "desplazar", dy: a === "arriba" ? -300 : 300 });
    if (a === "no_se_puede" && !confirm("¿Seguro? El ticket pasará a otra forma de facturarlo.")) return;
    return eventoVivo(t, { tipo: a });
  }
  if (el.dataset.captchaAccion && t) {
    el.disabled = true;
    const r = await sb.rpc("cambiar_captcha", { p_id: t.id, p_accion: el.dataset.captchaAccion });
    if (r.error || !r.data) { el.disabled = false; return toast(r.error ? "No se pudo: " + r.error.message : "Ese código ya expiró."); }
    if ($("hCap")) $("hCap").value = "";
    return toast(el.dataset.captchaAccion === "otra" ? "Pidiendo otra imagen al portal…" : "Trayendo el audio del portal…");
  }
  if ("captcha" in el.dataset && t) {
    const c = $("hCap").value.trim(); if (!c) return toast("Escribe el código que ves en la imagen.");
    const r = await sb.rpc("responder_captcha", { p_id: t.id, p_codigo: c });
    if (r.data) return toast("Código enviado; seguimos en el portal.");
    // Se tardó y el código caducó: sin hacer nada más, se vuelve a abrir el portal y llega una imagen nueva
    if ($("hCap")) $("hCap").value = "";
    const r2 = await sb.rpc("resolver_codigo", { p_id: t.id });
    if (r2.data === "en_cola") { t.estado = "en_cola"; t.captcha_pedido = null; pintar(); pintarHoja(); }
    return toast("Ese código ya caducó. Abrimos el portal otra vez: en unos segundos aparece uno nuevo.");
  }
  if ("celular" in el.dataset && t) return facturarEnCelular(t);
  if ("yaFacture" in el.dataset && t) {
    if (!confirm("¿El portal ya te dijo que la factura se generó?")) return;
    return marcarFacturadoCelular(t, "manual");
  }
  if ("copiar" in el.dataset) {
    try { await navigator.clipboard.writeText(el.dataset.copiar); toast("Copiado: " + el.dataset.copiar); }
    catch { toast(el.dataset.copiar); }
    return;
  }
  if ("resolver" in el.dataset && t) {
    el.disabled = true;
    const r = await sb.rpc("resolver_codigo", { p_id: t.id });
    if (r.error || r.data !== "en_cola") { el.disabled = false; return toast(r.error ? "No se pudo: " + r.error.message : "Este ticket ya no necesita código."); }
    t.estado = "en_cola"; pintar(); pintarHoja();
    return toast("Abriendo el portal; no cierres la app.");
  }
  if ("responder" in el.dataset && t) {
    const resp = {};
    document.querySelectorAll("[data-preg]").forEach(i => resp[i.dataset.preg] = i.value.trim());
    const faltan = [...document.querySelectorAll("select[data-preg]")].filter(i => !i.value);
    if (faltan.length) return toast("Elige una opción en cada lista.");
    el.disabled = true;
    const r = await sb.rpc("responder_pregunta", { p_id: t.id, p_respuesta: resp });
    if (r.error) { el.disabled = false; return toast("No se pudo enviar: " + r.error.message); }
    t.pregunta = null; pintar();
    return toast(r.data === "expirada" ? "Esa pregunta ya no está activa." : "Gracias, seguimos en el portal.");
  }
  if ("borrar" in el.dataset && t) {
    if (el.dataset.seguro !== "1") { el.dataset.seguro = "1"; el.textContent = "Toca otra vez para borrar"; return; }
    const r = await sb.from("tickets").delete().eq("id", t.id).select("id");
    if (r.error) return toast("No se pudo borrar: " + r.error.message);
    if (!r.data?.length) return toast("Ahora mismo lo estamos procesando; bórralo en un momento.");
    tickets = tickets.filter(x => x !== t); abierto = null; pintar(); return toast("Ticket borrado");
  }
  if ("avisos" in el.dataset) {
    el.disabled = true; el.textContent = "Activando…";
    const ok = await suscribirAvisos(true).catch(() => false);
    pintar();
    return toast(ok ? "Listo: te avisaremos en este dispositivo." : "No se activaron los avisos.");
  }
  if ("salir" in el.dataset) { await sb.auth.signOut(); return; }
});
document.addEventListener("keydown", e => { if (e.key === "Escape" && abierto) { abierto = null; pintar(); } });
// Cerrar la hoja deslizándola hacia abajo desde su parte de arriba (como en iOS/Android)
(() => {
  let y0 = 0, dy = 0, t0 = 0, hoja = null, arrastrando = false;
  document.addEventListener("touchstart", e => {
    const h = e.target.closest("#capaHoja .hoja");
    if (!h || e.touches.length !== 1 || e.target.closest("input, select, textarea")) return;
    // Solo desde la franja de arriba (asa y título): el resto de la hoja se desplaza normal
    if (e.touches[0].clientY - h.getBoundingClientRect().top > 90) return;
    hoja = h; y0 = e.touches[0].clientY; dy = 0; t0 = Date.now(); arrastrando = false;
  }, { passive: true });
  document.addEventListener("touchmove", e => {
    if (!hoja) return;
    dy = e.touches[0].clientY - y0;
    if (!arrastrando) {
      if (dy < 6) { if (dy < -6) hoja = null; return; }   // hacia arriba: es scroll normal
      arrastrando = true; hoja.style.transition = "none";
    }
    e.preventDefault();
    hoja.style.transform = `translateY(${Math.max(0, dy)}px)`;
    const velo = document.querySelector("#capaHoja .velo"); if (velo) velo.style.opacity = String(Math.max(0, 1 - dy / 400));
  }, { passive: false });
  document.addEventListener("touchend", () => {
    if (!hoja) return;
    const h = hoja; hoja = null;
    if (!arrastrando) return;
    const rapido = dy / Math.max(1, Date.now() - t0) > 0.5;
    h.style.transition = "transform .2s ease";
    if (dy > 110 || (rapido && dy > 40)) {
      h.style.transform = "translateY(100%)";
      setTimeout(() => { abierto = null; firmaHoja = ""; pintar(); }, 180);
    } else {
      h.style.transform = "";
      const velo = document.querySelector("#capaHoja .velo"); if (velo) velo.style.opacity = "";
    }
  });
})();


function traducir(m) {
  if (/Invalid login/i.test(m)) return "Correo o contraseña incorrectos.";
  if (/Email not confirmed/i.test(m)) return "Confirma tu correo primero (revisa tu bandeja y spam).";
  if (/already registered/i.test(m)) return "Ese correo ya tiene cuenta. Entra con tu contraseña.";
  if (/at least/i.test(m)) return "La contraseña debe tener al menos 8 caracteres.";
  return m;
}

/* ------------------------------------------------------------------ sesión y avisos en vivo */
let canal = null;
async function alEntrar(session) {
  usuario = session?.user || null;
  if (canal) { sb.removeChannel(canal); canal = null; }
  if (!usuario) { perfil = null; tickets = []; facturas = []; return pintar(); }
  await cargar();
  if (location.hash === "#foto" && perfil) { vista = "nuevo"; history.replaceState(null, "", location.pathname); }
  pintar();
  pedirLlave();                              // lista para cuando toque «Activar avisos»
  suscribirAvisos(false).catch(() => {});   // renueva la suscripción si el permiso ya estaba dado
  abrirDesdeAviso();
  canal = sb.channel("mis-tickets")
    .on("postgres_changes", { event: "*", schema: "public", table: "tickets", filter: `user_id=eq.${usuario.id}` }, async (ev) => {
      const antes = new Map(tickets.map(t => [t.id, t]));
      const nuevo = ev.new && ev.new.id ? ev.new : null;
      if (ev.eventType === "DELETE") tickets = tickets.filter(t => t.id !== ev.old?.id);
      // Postgres no manda en el aviso las columnas grandes que no cambiaron (p. ej. «datos» cuando solo cambia
      // captcha_pedido): llegan vacías o como «unchanged_toast». Se conserva lo que ya teníamos.
      else if (nuevo && ev.eventType === "UPDATE" && antes.has(nuevo.id)) tickets = tickets.map(t => t.id !== nuevo.id ? t
        : { ...t, ...Object.fromEntries(Object.entries(nuevo).filter(([k, v]) => v !== undefined && v !== "unchanged_toast"
              && !(v === null && t[k] && typeof t[k] === "object" && k === "datos"))) });
      else if (nuevo && ev.eventType === "INSERT") tickets = [nuevo, ...tickets.filter(t => t.id !== nuevo.id)];
      else await cargar();
      // Las facturas solo cambian cuando un ticket termina: entonces sí se piden
      if (nuevo?.estado === "facturado" && antes.get(nuevo.id)?.estado !== "facturado") {
        const f = await sb.from("facturas").select("*").order("creado", { ascending: false });
        if (!f.error) facturas = f.data || [];
      }
      pintarSuave();
      for (const t of tickets) {
        const a = antes.get(t.id);
        if (ocultarCodigo(t)) continue;
        if (t.captcha_pedido && !a?.captcha_pedido) toast(`${nombreComercio(t)}: escribe el código de seguridad`);
        if (t.falta_codigo && t.estado === "requiere_usuario" && !(a?.falta_codigo && a?.estado === "requiere_usuario"))
          toast(`${nombreComercio(t)}: falta el código de seguridad; ábrelo y toca «Resolver código»`);
        if (t.pregunta && !a?.pregunta) toast(`${nombreComercio(t)}: el portal pide un dato, ábrelo para responder`);
        if (t.estado === "facturado" && a && a.estado !== "facturado") toast(`Factura lista: ${nombreComercio(t)}`);
      }
    }).subscribe();
}
// Al volver a la app (sobre todo la nativa del iPhone, donde iOS corta la conexión en segundo plano) se recargan
// los tickets: si no, la pantalla se quedaba con el estado viejo y no salían «Resolver código» ni «Facturar» (13/dic).
// Mientras está a la vista también se recarga cada 20 s, por si la conexión en vivo se cayó.
async function refrescar() {
  if (!usuario || document.visibilityState !== "visible") return;
  const escribiendo = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
  if (escribiendo) return;   // no borrar un código o un dato a medio escribir
  try {
    const antes = JSON.stringify([tickets, facturas, codigos]);
    await cargar();
    if (JSON.stringify([tickets, facturas, codigos]) !== antes) pintarSuave();
  } catch (_) {}
}
document.addEventListener("visibilitychange", refrescar);
window.addEventListener("focus", refrescar);
setInterval(refrescar, 20000);
// El operador con un código de cliente abierto: se recarga cada 3 s (esos tickets no llegan por la conexión en vivo)
setInterval(() => { if (oper.soy && abierto && codigos.some(x => x.id === abierto)) refrescar(); }, 3000);
// Desde el atajo de Apple Pay (o un enlace): …/#foto abre directo la pantalla de la foto
window.addEventListener("hashchange", () => {
  if (location.hash !== "#foto" || !usuario || !perfil) return;
  history.replaceState(null, "", location.pathname); vista = "nuevo"; abierto = null; pintar();
});
sb.auth.onAuthStateChange((_e, session) => { if ((session?.user?.id || null) !== (usuario?.id || null)) alEntrar(session); });
sb.auth.getSession().then(({ data }) => alEntrar(data.session));

if ("serviceWorker" in navigator && !window.Capacitor?.isNativePlatform?.()) {
  const habia = !!navigator.serviceWorker.controller;   // la primera visita no cuenta como "versión nueva"
  navigator.serviceWorker.register("sw.js", { updateViaCache: "none" }).then(reg => {
    // La app instalada puede quedarse días abierta: al volver a ella se busca versión nueva
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") reg.update().catch(() => {}); });
  }).catch(() => {});
  let recargando = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!habia || recargando) return;
    // Versión nueva lista: se aplica sola, salvo que estés escaneando o con una foto sin enviar
    if (document.querySelector(".escaner") || foto) return toast("Hay una versión nueva; se aplica la próxima vez que abras la app.");
    recargando = true; location.reload();
  });
}
