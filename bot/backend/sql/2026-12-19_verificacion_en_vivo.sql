-- Verificación en vivo: la persona (operador, o el dueño si no hay operador) usa la pantalla del bot desde la app.
-- La app solo puede AGREGAR eventos (clic, texto, tecla, desplazar, cambiar, listo, no_se_puede) mientras el bot
-- tiene la sesión activa; el bot los lee y los aplica en la página. Nadie más puede escribir en el ticket.
alter table tickets add column if not exists vivo_eventos jsonb not null default '[]'::jsonb;

create or replace function enviar_evento_vivo(p_id uuid, p_evento jsonb)
returns boolean language plpgsql security definer set search_path = public as $$
declare tipo text := p_evento->>'tipo';
begin
  if tipo is null or tipo not in ('clic', 'arrastrar', 'texto', 'tecla', 'desplazar', 'cambiar', 'listo', 'no_se_puede') then
    raise exception 'evento no válido';
  end if;
  if length(p_evento::text) > 500 then raise exception 'evento demasiado grande'; end if;
  update tickets set vivo_eventos = case when jsonb_array_length(vivo_eventos) >= 30 then vivo_eventos
                                         else vivo_eventos || jsonb_build_array(p_evento) end
   where id = p_id and (user_id = auth.uid() or es_operador())
     and datos->'vivo'->>'estado' = 'activo'
     and captcha_pedido is not null and captcha_pedido > now() - interval '1 minute';
  return found;
end $$;

revoke all on function enviar_evento_vivo(uuid, jsonb) from public, anon;
grant execute on function enviar_evento_vivo(uuid, jsonb) to authenticated;
