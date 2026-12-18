-- Los códigos de seguridad (captcha) de los portales los resuelve un OPERADOR (Rafa), no el cliente.
-- El cliente solo sube su ticket. El operador ve en su app la cola de tickets que esperan código, toca «Resolver»,
-- el bot abre el portal y le muestra la imagen; él escribe el código. Siempre lo resuelve una persona.
-- Si no hay operadores dados de alta, todo sigue como antes (el código se le pide al dueño del ticket).

create table if not exists operadores (
  user_id uuid primary key references auth.users(id) on delete cascade,
  creado  timestamptz not null default now()
);
alter table operadores enable row level security;   -- sin políticas: solo se lee con las funciones de abajo

create or replace function es_operador(p_uid uuid default auth.uid())
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from operadores where user_id = p_uid)
$$;

create or replace function info_operador()
returns jsonb language sql stable security definer set search_path = public as $$
  select jsonb_build_object('soy', es_operador(), 'hay', exists (select 1 from operadores))
$$;

-- El operador ve (solo) los tickets que esperan un código
drop policy if exists ticket_ver_operador on tickets;
create policy ticket_ver_operador on tickets for select to authenticated
  using (es_operador() and (falta_codigo or captcha_pedido is not null));

-- … y las imágenes/audios del código (no las fotos de los tickets ni las facturas)
drop policy if exists codigos_operador_ver on storage.objects;
create policy codigos_operador_ver on storage.objects for select to authenticated
  using (bucket_id = 'tickets' and name like '%/captcha/%' and public.es_operador());

create or replace function resolver_codigo(p_id uuid)
returns text language plpgsql security definer set search_path = public as $$
begin
  perform set_config('app.quien', case when es_operador() then 'operador' else 'usuario' end, true);
  update tickets set usuario_presente = now(), estado = 'en_cola', proximo_intento = now(),
         mensaje = 'abriendo el portal; en unos segundos te mostramos el código'
   where id = p_id and (user_id = auth.uid() or es_operador()) and falta_codigo
     and estado in ('requiere_usuario', 'error', 'en_cola');
  if found then return 'en_cola'; end if;
  return 'no_aplica';
end $$;

create or replace function responder_captcha(p_id uuid, p_codigo text)
returns boolean language plpgsql security definer set search_path = public as $$
begin
  update tickets set captcha_respuesta = left(trim(p_codigo), 20)
   where id = p_id and (user_id = auth.uid() or es_operador())
     and captcha_pedido is not null and captcha_pedido > now() - interval '5 minutes';
  return found;
end $$;

create or replace function cambiar_captcha(p_id uuid, p_accion text)
returns boolean language plpgsql security definer set search_path = public as $$
begin
  if p_accion not in ('otra', 'audio') then raise exception 'acción no válida'; end if;
  update tickets set captcha_accion = p_accion
   where id = p_id and (user_id = auth.uid() or es_operador())
     and captcha_pedido is not null and captcha_pedido > now() - interval '5 minutes';
  return found;
end $$;

grant execute on function es_operador(uuid), info_operador() to authenticated;
