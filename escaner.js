/* Escáner de tickets dentro de la app: abre la cámara, detecta el papel, guía al usuario, dispara solo cuando
   el ticket está completo, nítido y quieto, y lo recorta y endereza.

   Uso: const r = await Escaner.abrir();   // { blob, calidad } o null si se canceló / no hay cámara
   Sin librerías: el ticket es papel claro sobre un fondo más oscuro; se separa con un umbral (Otsu), se toma la
   mancha clara más grande y sus cuatro esquinas. Probado con video simulado (bot/pruebas/test_escaner.py). */
(function () {
  "use strict";
  const PROC = 240;          // lado mayor del cuadro que se analiza (rápido en el celular)
  const QUIETO = 6;          // cuadros seguidos sin moverse para disparar (~0.8 s)
  const NITIDO = 40;         // mismo umbral que revisarFoto (app.js)
  const MAX_PARTES = 4;
  // Para que el lector no confunda dígitos, el ticket (~40 letras por renglón) necesita ~550 px de ancho en la foto
  const ANCHO_LEGIBLE = 550;
  const LARGO = 2.2;         // alto/ancho a partir del cual "no cabe con letra legible" significa ticket largo

  // ------------------------------------------------------------ detección (funciones puras, se prueban aparte)
  function gris(px, n) {
    const g = new Uint8ClampedArray(n);
    for (let i = 0; i < n; i++) g[i] = (299 * px[4 * i] + 587 * px[4 * i + 1] + 114 * px[4 * i + 2]) / 1000;
    return g;
  }

  function otsu(g, desde = 0) {
    const h = new Array(256).fill(0);
    for (const v of g) if (v >= desde) h[v]++;
    let total = h.reduce((a, b) => a + b, 0), suma = 0;
    for (let i = 0; i < 256; i++) suma += i * h[i];
    let sB = 0, wB = 0, mejor = 0, umbral = 128;
    for (let t = 0; t < 256; t++) {
      wB += h[t]; if (!wB) continue;
      const wF = total - wB; if (!wF) break;
      sB += t * h[t];
      const mB = sB / wB, mF = (suma - sB) / wF, v = wB * wF * (mB - mF) ** 2;
      if (v > mejor) { mejor = v; umbral = t; }
    }
    return umbral;
  }

  // El papel es lo más claro. Con un fondo de dos tonos (mesa + mantel, granito con brillos) el primer umbral
  // puede juntar papel y fondo: entonces se vuelve a separar solo lo claro, hasta 2 veces.
  function detectar(g, w, h) {
    let t = otsu(g), d = mancha(g, w, h, t), primero = d;
    for (let i = 0; i < 2 && d.esquinas && (d.fraccion > 0.6 || tocaBordes(d.bordes) >= 2); i++) {
      const t2 = otsu(g, t + 1);
      if (t2 <= t || t2 > 235) break;
      t = t2; d = mancha(g, w, h, t);
      if (d.esquinas && d.fraccion >= 0.06 && tocaBordes(d.bordes) < 2) return d;
    }
    return primero;
  }

  function tocaBordes(b) { return b ? [b.arriba, b.abajo, b.izq, b.der].filter(n => n > 2).length : 0; }

  // Mancha clara más grande (vecinos de 4) → { area, esquinas [tl,tr,br,bl], bordes }
  function mancha(g, w, h, t) {
    const media = g.reduce((a, b) => a + b, 0) / g.length;
    const claro = new Uint8Array(g.length);
    for (let i = 0; i < g.length; i++) claro[i] = g[i] > t ? 1 : 0;
    const etiqueta = new Int32Array(g.length), pila = new Int32Array(g.length);
    let mejor = null, n = 0;
    for (let i0 = 0; i0 < g.length; i0++) {
      if (!claro[i0] || etiqueta[i0]) continue;
      n++;
      let tope = 0, area = 0, sMin = 1e9, sMax = -1e9, dMin = 1e9, dMax = -1e9;
      let tl, br, tr, bl, arriba = 0, abajo = 0, izq = 0, der = 0;
      pila[tope++] = i0; etiqueta[i0] = n;
      while (tope) {
        const i = pila[--tope], x = i % w, y = (i / w) | 0;
        area++;
        const s = x + y, d = x - y;
        if (s < sMin) { sMin = s; tl = [x, y]; }
        if (s > sMax) { sMax = s; br = [x, y]; }
        if (d > dMax) { dMax = d; tr = [x, y]; }
        if (d < dMin) { dMin = d; bl = [x, y]; }
        if (y <= 1) arriba++; if (y >= h - 2) abajo++; if (x <= 1) izq++; if (x >= w - 2) der++;
        if (x > 0 && claro[i - 1] && !etiqueta[i - 1]) { etiqueta[i - 1] = n; pila[tope++] = i - 1; }
        if (x < w - 1 && claro[i + 1] && !etiqueta[i + 1]) { etiqueta[i + 1] = n; pila[tope++] = i + 1; }
        if (y > 0 && claro[i - w] && !etiqueta[i - w]) { etiqueta[i - w] = n; pila[tope++] = i - w; }
        if (y < h - 1 && claro[i + w] && !etiqueta[i + w]) { etiqueta[i + w] = n; pila[tope++] = i + w; }
      }
      if (!mejor || area > mejor.area) mejor = { area, n, esquinas: [tl, tr, br, bl], bordes: { arriba, abajo, izq, der } };
    }
    if (!mejor) return { media, fraccion: 0 };
    mejor.fraccion = mejor.area / g.length;
    mejor.media = media;
    mejor.esquinas = envolvente(etiqueta, mejor.n, w, h) || mejor.esquinas;
    return mejor;
  }

  // Rectángulo (girado según la orientación del papel) que contiene TODOS los píxeles de la mancha.
  // Antes se usaban los 4 puntos extremos: con el papel curvo o con una orilla rota, el cuadrilátero
  // dejaba fuera pedazos del ticket. Orden: arriba-izq, arriba-der, abajo-der, abajo-izq.
  function envolvente(etiqueta, n, w, h) {
    let c = 0, sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0;
    for (let i = 0; i < etiqueta.length; i++) if (etiqueta[i] === n) {
      const x = i % w, y = (i / w) | 0;
      c++; sx += x; sy += y; sxx += x * x; syy += y * y; sxy += x * y;
    }
    if (c < 20) return null;
    const mx = sx / c, my = sy / c, cxx = sxx / c - mx * mx, cyy = syy / c - my * my, cxy = sxy / c - mx * my;
    let ang = 0.5 * Math.atan2(2 * cxy, cxx - cyy);          // eje largo
    // Solo se corrige un giro moderado; si el eje sale casi horizontal se toma el vertical como "alto"
    if (Math.abs(ang) > Math.PI / 4) ang -= Math.sign(ang) * Math.PI / 2;
    const ux = Math.cos(ang), uy = Math.sin(ang);            // eje "ancho" girado
    let a0 = 1e9, a1 = -1e9, b0 = 1e9, b1 = -1e9;
    for (let i = 0; i < etiqueta.length; i++) if (etiqueta[i] === n) {
      const x = (i % w) - mx, y = ((i / w) | 0) - my;
      const a = x * ux + y * uy, b = -x * uy + y * ux;
      if (a < a0) a0 = a; if (a > a1) a1 = a; if (b < b0) b0 = b; if (b > b1) b1 = b;
    }
    const punto = (a, b) => [mx + a * ux - b * uy, my + a * uy + b * ux];
    return [punto(a0, b0), punto(a1, b0), punto(a1, b1), punto(a0, b1)];
  }

  // Qué decirle al usuario (o null si ya está listo para disparar)
  function diagnostico(d, w, h) {
    if (d.media < 45) return "Necesitamos más luz";
    if (!d.esquinas || d.fraccion < 0.06) return "Apunta al ticket";
    const b = d.bordes, toca = n => n > 2;
    if (d.fraccion > 0.85 && toca(b.arriba) && toca(b.abajo) && toca(b.izq) && toca(b.der))
      return "Aléjate o pon el ticket sobre algo más oscuro";
    if (toca(b.izq) || toca(b.der)) return "Aléjate un poco: que se vean los dos lados";
    if (toca(b.arriba) || toca(b.abajo)) return "Que se vea completo, de arriba a abajo";
    if (d.fraccion < 0.15) return "Acércate";
    return null;
  }

  // Homografía: del rectángulo de salida (0..W, 0..H) al cuadrilátero de la foto
  function homografia(q, W, H) {
    const src = [[0, 0], [W, 0], [W, H], [0, H]], A = [], b = [];
    for (let k = 0; k < 4; k++) {
      const [x, y] = src[k], [u, v] = q[k];
      A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.push(u);
      A.push([0, 0, 0, x, y, 1, -v * x, -v * y]); b.push(v);
    }
    for (let c = 0; c < 8; c++) {   // Gauss con pivote
      let p = c; for (let r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[p][c])) p = r;
      [A[c], A[p]] = [A[p], A[c]]; [b[c], b[p]] = [b[p], b[c]];
      for (let r = 0; r < 8; r++) if (r !== c) {
        const f = A[r][c] / A[c][c];
        for (let k = c; k < 8; k++) A[r][k] -= f * A[c][k];
        b[r] -= f * b[c];
      }
    }
    return b.map((v, i) => v / A[i][i]);
  }

  // Ancho y alto del ticket (promedio de lados opuestos) en las unidades de las esquinas
  function medidas(q) {
    return { ancho: (distancia(q[0], q[1]) + distancia(q[3], q[2])) / 2,
             alto: (distancia(q[0], q[3]) + distancia(q[1], q[2])) / 2 };
  }

  // Qué decir en el modo por partes (o null si esta parte ya se puede tomar)
  function diagnosticoParte(d, indice, anchoVideo, minimo) {
    if (d.media < 45) return "Necesitamos más luz";
    if (!d.esquinas || d.fraccion < 0.06) return "Apunta al ticket";
    const b = d.bordes, toca = n => n > 2;
    if (toca(b.izq) || toca(b.der)) return "Aléjate un poco: que se vean los dos lados";
    if (anchoVideo < minimo) return "Acércate más";
    if (indice === 0 && toca(b.arriba)) return "Sube: que se vea el principio del ticket";
    if (indice > 0 && !toca(b.arriba)) return "Baja a la siguiente foto";
    return null;
  }

  // Huella chica del ticket (para saber si ya te moviste después de tomar una parte)
  function huella(g, w, h, q) {
    const xs = q.map(p => p[0]), ys = q.map(p => p[1]);
    const x0 = Math.max(0, Math.min(...xs)), x1 = Math.min(w - 1, Math.max(...xs));
    const y0 = Math.max(0, Math.min(...ys)), y1 = Math.min(h - 1, Math.max(...ys));
    const out = new Float32Array(24 * 24);
    for (let j = 0; j < 24; j++) for (let i = 0; i < 24; i++)
      out[j * 24 + i] = g[Math.round(y0 + (y1 - y0) * j / 23) * w + Math.round(x0 + (x1 - x0) * i / 23)];
    return out;
  }
  function diferencia(a, b) { let s = 0; for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]); return s / a.length; }

  function distancia(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]); }

  // Agranda el cuadrilátero un poco hacia afuera (no cortar el borde del ticket)
  function holgura(q, f = 0.035) {
    const cx = q.reduce((s, p) => s + p[0], 0) / 4, cy = q.reduce((s, p) => s + p[1], 0) / 4;
    return q.map(([x, y]) => [x + (x - cx) * f * 2, y + (y - cy) * f * 2]);
  }

  // Recorta y endereza desde la imagen completa (canvas de origen)
  // maximo: lado mayor; area: píxeles totales. Un ticket largo y angosto se limita por área, no por el lado mayor
  // (con la cámara 4K del iPhone un ticket de 4000 px de alto se reducía a 2400 y perdía el ancho legible)
  function enderezar(origen, q, maximo = 6000, area = 5e6) {
    q = holgura(q);
    const sw = origen.width, sh = origen.height;
    const ancho = (distancia(q[0], q[1]) + distancia(q[3], q[2])) / 2;
    const alto = (distancia(q[0], q[3]) + distancia(q[1], q[2])) / 2;
    const k = Math.min(1, maximo / Math.max(ancho, alto), Math.sqrt(area / Math.max(1, ancho * alto)));
    const W = Math.max(1, Math.round(ancho * k)), H = Math.max(1, Math.round(alto * k));
    const m = homografia(q, W, H);
    const src = origen.getContext("2d").getImageData(0, 0, sw, sh).data;
    const out = document.createElement("canvas"); out.width = W; out.height = H;
    const ctx = out.getContext("2d"), img = ctx.createImageData(W, H), dst = img.data;
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
      const z = m[6] * x + m[7] * y + 1;
      let u = (m[0] * x + m[1] * y + m[2]) / z, v = (m[3] * x + m[4] * y + m[5]) / z;
      u = Math.min(sw - 1.001, Math.max(0, u)); v = Math.min(sh - 1.001, Math.max(0, v));
      const x0 = u | 0, y0 = v | 0, fx = u - x0, fy = v - y0, o = 4 * (y * W + x);
      const a = 4 * (y0 * sw + x0), b2 = a + 4, c = a + 4 * sw, d = c + 4;
      for (let ch = 0; ch < 3; ch++)
        dst[o + ch] = (src[a + ch] * (1 - fx) + src[b2 + ch] * fx) * (1 - fy) + (src[c + ch] * (1 - fx) + src[d + ch] * fx) * fy;
      dst[o + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
    return out;
  }

  // Nitidez de la zona del ticket (percentil 99.5 del laplaciano en lo claro, a 800 px de lado mayor)
  function nitidez(canvas) {
    const k = Math.min(1, 800 / Math.max(canvas.width, canvas.height));
    const w = Math.max(3, Math.round(canvas.width * k)), h = Math.max(3, Math.round(canvas.height * k));
    const c = document.createElement("canvas"); c.width = w; c.height = h;
    const cx = c.getContext("2d", { willReadFrequently: true }); cx.drawImage(canvas, 0, 0, w, h);
    const g = gris(cx.getImageData(0, 0, w, h).data, w * h), lap = [];
    for (let y = 1; y < h - 1; y++) for (let x = 1; x < w - 1; x++) {
      const i = y * w + x;
      if (g[i] > 150) lap.push(Math.abs(g[i - w] + g[i + w] + g[i - 1] + g[i + 1] - 4 * g[i]));
    }
    if (lap.length < 50) return 0;
    lap.sort((a, b) => a - b);
    return lap[Math.floor(lap.length * 0.995)];
  }

  // ------------------------------------------------------------ interfaz
  function crearCapa() {
    const d = document.createElement("div");
    d.className = "escaner";
    d.innerHTML = `
      <video playsinline muted autoplay></video>
      <svg class="esc-contorno" preserveAspectRatio="xMidYMid meet"><polygon points=""/></svg>
      <div class="esc-sombra" hidden></div>
      <div class="esc-msg" role="status" aria-live="polite">Abriendo la cámara…</div>
      <div class="esc-cuenta" hidden></div>
      <div class="esc-botones">
        <button type="button" class="btn" data-esc="cancelar">Cancelar</button>
        <button type="button" class="esc-disparo" data-esc="disparar" aria-label="Tomar foto ya"></button>
        <button type="button" class="btn" data-esc="terminar" hidden>Ya terminé</button>
      </div>`;
    document.body.appendChild(d);
    return d;
  }

  async function abrir() {
    if (!navigator.mediaDevices?.getUserMedia) return { sistema: true };
    const capa = crearCapa();
    const video = capa.querySelector("video"), msg = capa.querySelector(".esc-msg");
    const poligono = capa.querySelector("polygon"), svg = capa.querySelector("svg");
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: false,
        video: { facingMode: { ideal: "environment" }, width: { ideal: 3840 }, height: { ideal: 3840 }, resizeMode: { ideal: "none" } } });
    } catch (e) {
      msg.textContent = e.name === "NotAllowedError"
        ? "No nos diste permiso para la cámara." : "No pudimos abrir la cámara.";
      capa.querySelector(".esc-botones").innerHTML = `
        <button type="button" class="btn" data-esc="cancelar">Cancelar</button>
        <button type="button" class="btn prim" data-esc="sistema">Tomar la foto con la cámara del celular</button>`;
      return await new Promise(resolve => capa.addEventListener("click", ev => {
        const b = ev.target.closest("[data-esc]"); if (!b) return;
        if (b.dataset.esc === "sistema") document.getElementById("inFoto")?.click();
        capa.remove(); resolve(null);
      }));
    }
    video.srcObject = stream;
    try {   // enfoque y exposición continuos (Android/Chrome; iPhone lo ignora sin error)
      const pista = stream.getVideoTracks()[0], cap = pista.getCapabilities ? pista.getCapabilities() : {};
      const avanzado = {};
      if (cap.focusMode?.includes("continuous")) avanzado.focusMode = "continuous";
      if (cap.exposureMode?.includes("continuous")) avanzado.exposureMode = "continuous";
      if (Object.keys(avanzado).length) pista.applyConstraints({ advanced: [avanzado] }).catch(() => {});
    } catch (_) {}
    await video.play().catch(() => {});
    await new Promise(r => video.videoWidth ? r() : video.addEventListener("loadedmetadata", r, { once: true }));

    const peq = document.createElement("canvas"), pctx = peq.getContext("2d", { willReadFrequently: true });
    let ultimo = null, quietos = 0, terminado = false, cuadro = 0, nitidezActual = 0;
    let modoPartes = false, partes = [], huellaAnterior = null, ultimaG = null, pausaHasta = 0, total = null;
    const sombra = capa.querySelector(".esc-sombra"), cuenta = capa.querySelector(".esc-cuenta");
    const minimo = () => Math.min(ANCHO_LEGIBLE, 0.8 * Math.min(video.videoWidth, video.videoHeight));

    function entrarPartes(estimadas = null) {
      modoPartes = true; quietos = 0; total = estimadas;
      capa.classList.add("esc-partes");
      guia();
    }
    function guia() {
      sombra.hidden = false;
      sombra.className = "esc-sombra " + (partes.length ? "esc-sombra-arriba" : "esc-sombra-abajo");
      sombra.textContent = partes.length ? "aquí, un poco de lo anterior" : "esto va en la siguiente foto";
      cuenta.hidden = false;
      cuenta.textContent = `Foto ${partes.length + 1}${total ? " de " + Math.max(total, partes.length + 1) : ""}`;
      capa.querySelector('[data-esc="terminar"]').hidden = !partes.length;
    }

    function cerrar() { terminado = true; stream.getTracks().forEach(t => t.stop()); capa.remove(); }

    // Solo se copia del video la zona del ticket (y reducida si basta): en 4K copiar todo el cuadro es lento
    function capturar(q, maximo = 6000, area = 5e6) {
      const vw = video.videoWidth, vh = video.videoHeight;
      if (!q) {
        const full = document.createElement("canvas"); full.width = vw; full.height = vh;
        full.getContext("2d").drawImage(video, 0, 0, vw, vh);
        return full;
      }
      const s = vw / peq.width;
      let quad = holgura(q.map(([x, y]) => [x * s, y * s]), 0.06);
      const x0 = Math.max(0, Math.floor(Math.min(...quad.map(p => p[0])))), y0 = Math.max(0, Math.floor(Math.min(...quad.map(p => p[1]))));
      const x1 = Math.min(vw, Math.ceil(Math.max(...quad.map(p => p[0])))), y1 = Math.min(vh, Math.ceil(Math.max(...quad.map(p => p[1]))));
      const k = Math.min(1, (maximo * 1.15) / Math.max(x1 - x0, y1 - y0),
                         Math.sqrt(area * 1.6 / Math.max(1, (x1 - x0) * (y1 - y0))));
      const zona = document.createElement("canvas");
      zona.width = Math.max(1, Math.round((x1 - x0) * k)); zona.height = Math.max(1, Math.round((y1 - y0) * k));
      zona.getContext("2d").drawImage(video, x0, y0, x1 - x0, y1 - y0, 0, 0, zona.width, zona.height);
      quad = q.map(([x, y]) => [(x * s - x0) * k, (y * s - y0) * k]);
      return enderezar(zona, quad, maximo, area);
    }

    // El video del celular no es tan nítido como una foto: entre varios cuadros seguidos se queda el más nítido
    async function mejorCaptura(q, cuantos = 5) {
      let mejor = null, mejorN = -1;
      for (let i = 0; i < cuantos; i++) {
        if (i) await new Promise(r => (video.requestVideoFrameCallback ? video.requestVideoFrameCallback(() => r()) : setTimeout(r, 70)));
        const c = capturar(q);
        const n = nitidez(c);
        if (n > mejorN) { mejor = c; mejorN = n; }
      }
      return { canvas: mejor, nitidez: mejorN };
    }

    let tomarParte;
    return await new Promise(resolve => {
      const aBlob = c => new Promise(r => c.toBlob(r, "image/jpeg", 0.88));
      const fin = async (canvas, extra = {}) => {
        const camara = `${video.videoWidth}x${video.videoHeight}`;   // antes de apagar la cámara (luego da 0x0)
        cerrar();
        if (!canvas) return resolve(null);
        const lista = Array.isArray(canvas) ? canvas : [canvas];
        const blobs = await Promise.all(lista.map(aBlob));
        resolve({ blob: blobs[0], partes: blobs.length > 1 ? blobs : null,
                  camara, ...extra });
      };
      capa.addEventListener("click", ev => {
        const b = ev.target.closest("[data-esc]"); if (!b) return;
        if (b.dataset.esc === "cancelar") return fin(null);
        if (b.dataset.esc === "sistema") {
          // iPhone solo abre el selector de fotos dentro del mismo toque: se abre aquí mismo, sin esperar
          document.getElementById("inFoto")?.click();
          cerrar(); return resolve(null);
        }
        if (b.dataset.esc === "terminar") return partes.length ? fin(partes, { manual: true }) : null;
        if (b.dataset.esc === "disparar") {
          if (!modoPartes) return mejorCaptura(ultimo, 2).then(m => fin(m.canvas, { manual: true, nitidez: Math.round(m.nitidez) }));
          return tomarParte(ultimo, ultimaG, true);
        }
      });

      tomarParte = async (q, g, manual = false) => {
        if (!q) return;
        partes.push((await mejorCaptura(q, manual ? 2 : 5)).canvas);
        const d = ultimoD;
        const veFinal = d && d.bordes && !(d.bordes.abajo > 2);
        if (veFinal || partes.length >= MAX_PARTES || (manual && veFinal)) return fin(partes, { nitidez: Math.round(nitidezActual) });
        huellaAnterior = g ? huella(g, peq.width, peq.height, q) : null;
        quietos = 0; pausaHasta = Date.now() + 700;
        capa.classList.add("esc-listo"); setTimeout(() => capa.classList.remove("esc-listo"), 400);
        guia();
      };
      let ultimoD = null;

      let ocupado = false;
      function paso() {
        if (terminado || ocupado) return;
        const vw = video.videoWidth, vh = video.videoHeight;
        const k = PROC / Math.max(vw, vh), w = Math.round(vw * k), h = Math.round(vh * k);
        if (peq.width !== w) { peq.width = w; peq.height = h; svg.setAttribute("viewBox", `0 0 ${w} ${h}`); }
        pctx.drawImage(video, 0, 0, w, h);
        const g = gris(pctx.getImageData(0, 0, w, h).data, w * h);
        const d = detectar(g, w, h);
        ultimoD = d; ultimaG = g;
        const s = vw / w;
        let aviso = null;
        if (!modoPartes) {
          aviso = diagnostico(d, w, h);
          const b = d.bordes || {}, toca = n => n > 2;
          if (d.esquinas && (toca(b.arriba) || toca(b.abajo)) && !toca(b.izq) && !toca(b.der) && d.fraccion <= 0.85) {
            // Se sale por arriba o por abajo pero no por los lados: un ticket corto así de cerca ya tocaría los
            // lados, así que si lo que se ve es alargado, el ticket es largo → por partes
            const m = medidas(d.esquinas);
            if (m.alto / m.ancho > LARGO) { entrarPartes(); aviso = null; }   // aún no se sabe en cuántas
          }
          if (!aviso && !modoPartes) {
            // Cabe completo: ¿con letra legible? Si no, y es alargado, se toma por partes
            const m = medidas(d.esquinas), anchoVideo = m.ancho * s;
            if (anchoVideo < minimo()) {
              if (m.alto / m.ancho > LARGO) {
                // Para que la letra se lea, el ticket debe verse (minimo / ancho) veces más grande; cada foto
                // aprovecha ~80% del alto (lo demás es el traslape con la anterior)
                const n = Math.min(MAX_PARTES, Math.max(2, Math.ceil(m.alto * s * (minimo() / anchoVideo) / (0.8 * vh))));
                entrarPartes(n);
                aviso = `Ticket largo: lo tomamos en ${n} fotos. Acércate a la parte de arriba`;
              }
              else aviso = "Acércate";
            }
          }
        }
        if (modoPartes && aviso === null) {
          aviso = diagnosticoParte(d, partes.length, d.esquinas ? medidas(d.esquinas).ancho * s : 0, minimo());
          if (!aviso && Date.now() < pausaHasta) aviso = `Foto ${partes.length} lista. Baja a la siguiente`;
          if (!aviso && huellaAnterior && diferencia(huella(g, w, h, d.esquinas), huellaAnterior) < 12)
            aviso = `Foto ${partes.length} lista. Baja a la siguiente`;
        }
        poligono.setAttribute("points", d.esquinas ? d.esquinas.map(p => p.join(",")).join(" ") : "");
        if (!aviso) {
          const mov = ultimo ? Math.max(...d.esquinas.map((p, i) => distancia(p, ultimo[i]))) / w : 1;
          // Por partes el usuario va bajando la cámara: basta con menos quietud (la nitidez sigue mandando)
          quietos = mov < (modoPartes ? 0.03 : 0.02) ? quietos + 1 : 0;
          // La nitidez cuesta más: se mide cada 3 cuadros, sobre el ticket a buena resolución
          if (cuadro++ % 3 === 0) {
            const vista = capturar(d.esquinas, 800, 800 * 800);
            nitidezActual = nitidez(vista);
          }
          if (quietos < 2) aviso = "No te muevas…";
          else if (nitidezActual < NITIDO) aviso = "Enfocando… no te muevas";
          else if (quietos >= (modoPartes ? 3 : QUIETO)) {
            if (modoPartes) {
              ocupado = true;
              msg.textContent = "Tomando…";
              return tomarParte(d.esquinas, g).then(() => {
                ocupado = false;
                if (!terminado) { msg.textContent = `Foto ${partes.length} lista. Baja a la siguiente`; setTimeout(() => requestAnimationFrame(paso), 90); }
              });
            }
            else {
              capa.classList.add("esc-listo"); msg.textContent = "¡Listo!";
              terminado = true;   // deja de analizar mientras elige el mejor cuadro
              return mejorCaptura(d.esquinas).then(m => { terminado = false; fin(m.canvas, { nitidez: Math.round(m.nitidez) }); });
            }
          } else aviso = "Así, quieto…";
        } else quietos = 0;
        ultimo = d.esquinas || null;
        if (terminado) return;
        capa.classList.toggle("esc-ok", !aviso || /quieto|muevas/.test(aviso));
        msg.textContent = aviso;
        setTimeout(() => requestAnimationFrame(paso), 90);
      }
      paso();
    });
  }

  window.Escaner = { abrir, _prueba: { gris, otsu, detectar, mancha, diagnostico, diagnosticoParte, medidas, huella, diferencia, homografia, enderezar, nitidez } };
})();
