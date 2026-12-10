-- Verificación automática de portales: la primera factura correcta verifica el portal para todos;
-- una pantalla o factura que no cuadra lo regresa a revisión y deja un aviso al administrador.
alter table comercios add column if not exists verificado boolean not null default false;
alter table comercios add column if not exists verificado_en timestamptz;
alter table comercios add column if not exists ultima_falla text;

create table if not exists avisos (
  id bigserial primary key,
  creado timestamptz not null default now(),
  comercio_clave text,
  ticket_id uuid references tickets(id) on delete set null,
  mensaje text not null,
  visto boolean not null default false
);
alter table avisos enable row level security;   -- sin políticas: solo el bot (service role) y el administrador

-- Portales que ya facturaron bien antes de este cambio quedan verificados
update comercios c set verificado = true, verificado_en = now()
 where exists (select 1 from tickets t where t.comercio_clave = c.clave and t.estado = 'facturado');
