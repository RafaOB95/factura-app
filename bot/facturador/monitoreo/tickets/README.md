# Tickets de prueba para el monitoreo

Un JSON por comercio, con el nombre de su clave en `comercios.yaml` (p. ej. `walmart.json`).
Mismo formato que produce el lector: `folio`, `total`, `fecha` (AAAA-MM-DD), `rfc_emisor`, etc.
Usa un ticket real que ya hayas facturado: el portal responderá "ya facturado" y eso basta
para comprobar que la receta y el portal siguen funcionando. El monitoreo nunca emite.
