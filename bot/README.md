# Bot de facturación

Lee la foto del ticket (`lector.py`, OCR abierto) y factura en el portal del comercio (`facturador/`, Playwright).
Corre en un servidor y toma los tickets de la cola en Supabase (`backend/worker.py`).

Instalar en Ubuntu 24.04: ver `servidor/instalar.sh`. Después: `sudo factura-config`.
Ver lo que hace: `sudo journalctl -u factura-bot -f`.
