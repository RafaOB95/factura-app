-- Cuánto gasta cada ticket en IA (tokens y costo estimado a precios de la API)
create table if not exists uso_ia (
  id bigserial primary key,
  creado timestamptz not null default now(),
  ticket_id uuid references tickets(id) on delete set null,
  tipo text not null,                 -- lectura | agente | doctor
  modelo text,
  tokens_entrada integer not null default 0,
  tokens_salida integer not null default 0,
  tokens_cache integer not null default 0,
  costo_usd numeric(10,6)
);
create index if not exists ix_uso_ia_ticket on uso_ia (ticket_id);
create index if not exists ix_uso_ia_creado on uso_ia (creado desc);
alter table uso_ia enable row level security;

-- Resumen por ticket: comercio, cuántas llamadas y cuánto costó cada tipo
create or replace view uso_ia_por_ticket with (security_invoker = true) as
select t.id ticket_id, t.creado, t.estado, coalesce(t.comercio_clave, t.datos->>'comercio') comercio,
       count(u.id) llamadas,
       coalesce(sum(u.costo_usd) filter (where u.tipo = 'lectura'), 0) costo_lectura,
       coalesce(sum(u.costo_usd) filter (where u.tipo = 'agente'), 0) costo_agente,
       coalesce(sum(u.costo_usd) filter (where u.tipo = 'doctor'), 0) costo_doctor,
       coalesce(sum(u.costo_usd), 0) costo_total
  from tickets t left join uso_ia u on u.ticket_id = t.id
 group by t.id;
