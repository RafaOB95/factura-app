-- Código de seguridad: el usuario puede pedir otra imagen o escuchar el audio del portal
alter table tickets add column if not exists captcha_accion text;          -- 'otra' | 'audio' (lo pide la app)
alter table tickets add column if not exists captcha_opciones jsonb;       -- {"otra": true, "audio": true|false}
alter table tickets add column if not exists captcha_audio_path text;

create or replace function cambiar_captcha(p_id uuid, p_accion text) returns boolean
language plpgsql security definer set search_path = public as $$
begin
  if p_accion not in ('otra', 'audio') then raise exception 'acción no válida'; end if;
  update tickets set captcha_accion = p_accion
   where id = p_id and user_id = auth.uid()
     and captcha_pedido is not null and captcha_pedido > now() - interval '5 minutes';
  return found;
end $$;
revoke all on function cambiar_captcha(uuid, text) from public, anon;
grant execute on function cambiar_captcha(uuid, text) to authenticated;
