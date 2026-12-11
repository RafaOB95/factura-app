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

-- Cola justa para muchos usuarios a la vez:
--  * turnos: primero el usuario que no tiene nada en proceso (quien sube 20 tickets no frena a los demás);
--  * máximo 2 tickets a la vez por portal (muchas sesiones simultáneas desde la misma IP hacen que nos bloqueen);
--  * los que van a vencer primero, antes.
create or replace function tomar_trabajo(p_worker text, p_segundos integer default 300)
returns setof tickets language plpgsql security definer set search_path = public as $$
begin
  perform set_config('app.quien', 'worker:' || p_worker, true);
  update tickets set estado = 'manual', tomado_por = null, tomado_hasta = null,
         mensaje = 'el worker se interrumpió durante la emisión: revisar en el portal antes de reintentar'
   where estado = 'procesando' and tomado_hasta < now() and autorizado_en is not null;
  return query
  update tickets t set
      estado = 'procesando', tomado_por = p_worker,
      tomado_hasta = now() + make_interval(secs => p_segundos),
      intentos = t.intentos + 1
   where t.id = (
      select c.id from tickets c
       where (c.estado in ('subido', 'en_cola', 'por_emitir')
              or (c.estado = 'error' and c.intentos < 5)
              or (c.estado = 'procesando' and c.tomado_hasta < now() and c.autorizado_en is null))
         and c.proximo_intento <= now()
         and (c.comercio_clave is null or (
              select count(*) from tickets o
               where o.estado = 'procesando' and o.tomado_hasta > now() and o.comercio_clave = c.comercio_clave) < 2)
       order by (c.estado = 'por_emitir') desc,
                (select count(*) from tickets o
                  where o.estado = 'procesando' and o.tomado_hasta > now() and o.user_id = c.user_id),
                c.vence nulls last, c.creado
       for update of c skip locked
       limit 1)
  returning t.*;
end $$;
