-- Código de seguridad a demanda: si el usuario no está en la app, el bot no abre el portal a ciegas.
-- El ticket queda en "Falta el código" y, cuando el usuario toca «Resolver», vuelve a la cola de inmediato.
alter table tickets add column if not exists falta_codigo boolean not null default false;
alter table tickets add column if not exists usuario_presente timestamptz;

create or replace function resolver_codigo(p_id uuid) returns text
language plpgsql security definer set search_path = public as $$
begin
  perform set_config('app.quien', 'usuario', true);
  update tickets set usuario_presente = now(), estado = 'en_cola', proximo_intento = now(),
         mensaje = 'abriendo el portal; en unos segundos te mostramos el código'
   where id = p_id and user_id = auth.uid() and falta_codigo
     and estado in ('requiere_usuario', 'error', 'en_cola');
  if found then return 'en_cola'; end if;
  return 'no_aplica';
end $$;
revoke all on function resolver_codigo(uuid) from public, anon;
grant execute on function resolver_codigo(uuid) to authenticated;
