-- Copia de las fotos de los tickets atorados para que Claude (vía la base) las vea en caso de duda.
-- Sin políticas: solo el servidor (service role / postgres) la lee y escribe. Se borra a los 30 días.
create table if not exists fotos_revision (
  ticket_id uuid not null references tickets(id) on delete cascade,
  n int not null,
  tipo text not null default 'image/jpeg',
  b64 text not null,
  creado timestamptz not null default now(),
  primary key (ticket_id, n)
);
alter table fotos_revision enable row level security;
