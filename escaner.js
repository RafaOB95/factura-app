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
      if (!mejor || area > mejor.area) mejor = { area, esquinas: [tl, tr, br, bl], bordes: { arriba, abajo, izq, der } };
    }
    if (!mejor) return { media, fraccion: 0 };
    mejor.fraccion = mejor.area / g.length;
    mejor.media = media;
    return mejor;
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

  function distancia(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]); }

  // Agranda el cuadrilátero un poco hacia afuera (no cortar el borde del ticket)
  function holgura(q, f = 0.025) {
    const cx = q.reduce((s, p) => s + p[0], 0) / 4, cy = q.reduce((s, p) => s + p[1], 0) / 4;
    return q.map(([x, y]) => [x + (x - cx) * f * 2, y + (y - cy) * f * 2]);
  }

  // Recorta y endereza desde la imagen completa (canvas de origen)
  function enderezar(origen, q, maximo = 2000) {
    q = holgura(q);
    const sw = origen.width, sh = origen.height;
    const ancho = (distancia(q[0], q[1]) + distancia(q[3], q[2])) / 2;
    const alto = (distancia(q[0], q[3]) + distancia(q[1], q[2])) / 2;
    const k = Math.min(1, maximo / Math.max(ancho, alto));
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
      <div class="esc-msg" role="status" aria-live="polite">Abriendo la cámara…</div>
      <div class="esc-botones">
        <button type="button" class="btn" data-esc="cancelar">Cancelar</button>
        <button type="button" class="esc-disparo" data-esc="disparar" aria-label="Tomar foto ya"></button>
        <button type="button" class="btn" data-esc="sistema">Cámara normal</button>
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
      capa.remove();
      return { sistema: true, error: e.name };
    }
    video.srcObject = stream;
    await video.play().catch(() => {});
    await new Promise(r => video.videoWidth ? r() : video.addEventListener("loadedmetadata", r, { once: true }));

    const peq = document.createElement("canvas"), pctx = peq.getContext("2d", { willReadFrequently: true });
    let ultimo = null, quietos = 0, terminado = false, cuadro = 0, nitidezActual = 0;

    function cerrar() { terminado = true; stream.getTracks().forEach(t => t.stop()); capa.remove(); }

    // Solo se copia del video la zona del ticket (y reducida si basta): en 4K copiar todo el cuadro es lento
    function capturar(q, maximo = 2400) {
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
      const k = Math.min(1, (maximo * 1.15) / Math.max(x1 - x0, y1 - y0));
      const zona = document.createElement("canvas");
      zona.width = Math.max(1, Math.round((x1 - x0) * k)); zona.height = Math.max(1, Math.round((y1 - y0) * k));
      zona.getContext("2d").drawImage(video, x0, y0, x1 - x0, y1 - y0, 0, 0, zona.width, zona.height);
      quad = q.map(([x, y]) => [(x * s - x0) * k, (y * s - y0) * k]);
      return enderezar(zona, quad, maximo);
    }

    return await new Promise(resolve => {
      const fin = async (canvas, extra = {}) => {
        cerrar();
        if (!canvas) return resolve(null);
        const blob = await new Promise(r => canvas.toBlob(r, "image/jpeg", 0.88));
        resolve({ blob, ...extra });
      };
      capa.addEventListener("click", ev => {
        const b = ev.target.closest("[data-esc]"); if (!b) return;
        if (b.dataset.esc === "cancelar") return fin(null);
        if (b.dataset.esc === "sistema") {
          // iPhone solo abre el selector de fotos dentro del mismo toque: se abre aquí mismo, sin esperar
          document.getElementById("inFoto")?.click();
          cerrar(); return resolve(null);
        }
        if (b.dataset.esc === "disparar") return fin(capturar(ultimo), { manual: true });
      });

      function paso() {
        if (terminado) return;
        const vw = video.videoWidth, vh = video.videoHeight;
        const k = PROC / Math.max(vw, vh), w = Math.round(vw * k), h = Math.round(vh * k);
        if (peq.width !== w) { peq.width = w; peq.height = h; svg.setAttribute("viewBox", `0 0 ${w} ${h}`); }
        pctx.drawImage(video, 0, 0, w, h);
        const d = detectar(gris(pctx.getImageData(0, 0, w, h).data, w * h), w, h);
        let aviso = diagnostico(d, w, h);
        poligono.setAttribute("points", d.esquinas ? d.esquinas.map(p => p.join(",")).join(" ") : "");
        if (!aviso) {
          const mov = ultimo ? Math.max(...d.esquinas.map((p, i) => distancia(p, ultimo[i]))) / w : 1;
          quietos = mov < 0.02 ? quietos + 1 : 0;
          // La nitidez cuesta más: se mide cada 3 cuadros, sobre el ticket a buena resolución
          if (cuadro++ % 3 === 0) {
            const vista = capturar(d.esquinas, 800);
            nitidezActual = nitidez(vista);
          }
          if (quietos < 2) aviso = "No te muevas…";
          else if (nitidezActual < NITIDO) aviso = "Enfocando… no te muevas";
          else if (quietos >= QUIETO) {
            capa.classList.add("esc-listo"); msg.textContent = "¡Listo!";
            return fin(capturar(d.esquinas), { nitidez: Math.round(nitidezActual) });
          } else aviso = "Así, quieto…";
        } else quietos = 0;
        ultimo = d.esquinas || null;
        capa.classList.toggle("esc-ok", !aviso || /quieto|muevas/.test(aviso));
        msg.textContent = aviso;
        setTimeout(() => requestAnimationFrame(paso), 90);
      }
      paso();
    });
  }

  window.Escaner = { abrir, _prueba: { gris, otsu, detectar, mancha, diagnostico, homografia, enderezar, nitidez } };
})();
