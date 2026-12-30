# App nativa (iPhone y Android)

Es la misma app web (index.html, app.js…) empaquetada con Capacitor, más el escáner de documentos del sistema
(VisionKit en iPhone, ML Kit en Android) vía `@capgo/capacitor-document-scanner`.

- `npm run preparar` copia la web a `www/`.
- Al abrir, `arranque.js` usa la última versión publicada en GitHub Pages; si no hay conexión o llega incompleta, la copia de `www/`.
- **Android:** GitHub Actions compila el APK en cada cambio (Actions → "App Android" → Artifacts). También: `npm run android` abre Android Studio.
- **iPhone (sin pagar):** en una Mac con Xcode: `npm install`, `npm run ios`; en Xcode → App → Signing & Capabilities → Team = tu Apple ID; conecta el iPhone y ▶. Con cuenta gratuita la app dura 7 días.

Requisitos: Node 24+, Xcode reciente (iOS 16+), Android minSdk 26.
