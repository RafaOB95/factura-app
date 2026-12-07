# Backend

Base de datos (Supabase/Postgres) + worker que lleva cada ticket hasta su factura.

## Flujo de un ticket

```
subido ─(worker lee la foto)→ leido ─(usuario revisa y elige uso de CFDI)→ en_cola
  ─(worker SIMULA en el portal)→ listo ─(usuario toca "Facturar")→ por_emitir
  ─(worker EMITE, valida el XML y lo guarda)→ facturado
```

Salidas: `requiere_usuario` (CAPTCHA), `rechazado` (el portal no reconoce el ticket),
`manual` (sin receta o algo que revisar), `error` (se reintenta), `vencido`.

## Reglas de seguridad

- El usuario nunca cambia estados directo: solo con `confirmar_ticket(id, uso_cfdi)` y `autorizar_emision(id)`.
- Uso de CFDI: el perfil decide si se **pregunta en cada ticket** (`uso_cfdi_modo = 'preguntar'`) o si se usa
  **siempre el mismo** (`'fijo'`, p. ej. G03). Aun en modo fijo, un ticket puede llevar otro uso si se indica.
- Nada se emite sin simular antes y sin autorización del usuario.
- Si algo falla **después** de empezar a emitir, el ticket va a `manual`: nunca se reintenta solo
  (podría duplicar la factura).
- Antes de marcar `facturado` se valida el CFDI: timbrado, receptor = RFC del usuario, emisor = comercio,
  total = ticket, uso = el elegido. Si algo no cuadra, se guarda (existe ante el SAT) pero queda en revisión.
- Cada usuario ve solo sus tickets y facturas (RLS). Varios workers en paralelo no se pisan.

## Puesta en marcha en Supabase

1. Aplicar `supabase/migrations/*.sql` (en orden).
2. Crear buckets privados `tickets` y `facturas` en Storage.
3. `DATABASE_URL=... python -m backend.sembrar_comercios`
4. Programar `select marcar_vencidos();` una vez al día (pg_cron).
5. Correr el worker en un servidor con Chromium:
   `DATABASE_URL=... SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... ANTHROPIC_API_KEY=... python -m backend.worker`

## Copia local mientras se prueba

Con `CARPETA_FACTURAS=~/Desktop/factura`, el worker deja además una copia de cada factura con nombre
`AAAA-MM-DD Comercio Total.pdf/.xml`, sin sobrescribir nunca otra.

## Pruebas

Con un Postgres local: `TEST_DB=postgres://postgres@127.0.0.1:55432/postgres python -m backend.pruebas.test_backend`
