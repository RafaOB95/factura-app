-- Diagnósticos: qué pasó en cada falla (paso, error, texto de la página), para revisarlo desde cualquier lado
create table if not exists diagnosticos (
  id bigserial primary key,
  creado timestamptz not null default now(),
  ticket_id uuid references tickets(id) on delete cascade,
  comercio_clave text,
  origen text,            -- receta | agente | reparacion
  receta text,
  estado text,
  mensaje text,
  ultimo_paso jsonb,
  bitacora jsonb,
  url_final text,
  texto_pagina text
);
create index if not exists ix_diagnosticos_creado on diagnosticos (creado desc);
alter table diagnosticos enable row level security;   -- sin políticas: solo el bot y el administrador
