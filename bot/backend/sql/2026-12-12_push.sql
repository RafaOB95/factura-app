-- Avisos al celular de cada usuario (Web Push). Ver bot/backend/avisos.py
create table if not exists push_suscripciones (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references auth.users (id) on delete cascade,
  endpoint text not null unique,
  p256dh text not null,
  auth text not null,
  creado timestamptz not null default now()
);
alter table push_suscripciones enable row level security;
drop policy if exists push_propias on push_suscripciones;
create policy push_propias on push_suscripciones for all to authenticated
  using (user_id = auth.uid()) with check (user_id = auth.uid());

-- La app solo necesita la llave PÚBLICA (app_config no es legible desde la app)
create or replace function vapid_publica() returns text language sql stable security definer set search_path = public as
$$ select valor from app_config where clave = 'vapid_publica' $$;
revoke all on function vapid_publica() from public;
grant execute on function vapid_publica() to anon, authenticated;

-- Registrar (o mover a este usuario) la suscripción de este dispositivo
create or replace function guardar_suscripcion(p_endpoint text, p_p256dh text, p_auth text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then raise exception 'sin sesión'; end if;
  insert into push_suscripciones (user_id, endpoint, p256dh, auth) values (auth.uid(), p_endpoint, p_p256dh, p_auth)
  on conflict (endpoint) do update set user_id = auth.uid(), p256dh = excluded.p256dh, auth = excluded.auth;
end $$;
revoke all on function guardar_suscripcion(text, text, text) from public, anon;
grant execute on function guardar_suscripcion(text, text, text) to authenticated;
