-- Preguntas al usuario: cuando un portal pide un dato que no tenemos, la app se lo muestra
-- (texto libre o la misma lista de opciones del portal) y el bot sigue con la respuesta.
alter table tickets add column if not exists pregunta jsonb;               -- {motivo, captura, campos:[{sel, etiqueta, opciones:[[valor,texto]]|null, valor}]}
alter table tickets add column if not exists pregunta_pedida timestamptz;  -- el bot está esperando en vivo
alter table tickets add column if not exists pregunta_respuesta jsonb;     -- {sel: valor}

create or replace function responder_pregunta(p_id uuid, p_respuesta jsonb)
returns text language plpgsql security definer set search_path = public as $$
declare r jsonb;
begin
  if jsonb_typeof(p_respuesta) <> 'object' or length(p_respuesta::text) > 4000 then
    raise exception 'respuesta no válida';
  end if;
  -- El bot sigue esperando: le llega la respuesta en vivo
  update tickets set pregunta_respuesta = p_respuesta
   where id = p_id and user_id = auth.uid() and pregunta is not null
     and pregunta_pedida > now() - interval '10 minutes';
  if found then return 'en_vivo'; end if;
  -- El bot ya se rindió: se guarda la respuesta y el ticket vuelve a la cola para usarla
  perform set_config('app.quien', 'usuario', true);
  update tickets set
      datos = jsonb_set(datos, '{respuestas}', coalesce(datos->'respuestas', '{}'::jsonb) || p_respuesta),
      pregunta = null, pregunta_pedida = null, pregunta_respuesta = null,
      estado = 'en_cola', intentos = 0, proximo_intento = now(),
      mensaje = 'seguimos con los datos que nos diste'
   where id = p_id and user_id = auth.uid() and pregunta is not null
     and estado in ('requiere_usuario', 'rechazado', 'manual', 'error');
  if found then return 'en_cola'; end if;
  return 'expirada';
end $$;
revoke all on function responder_pregunta(uuid, jsonb) from public, anon;
grant execute on function responder_pregunta(uuid, jsonb) to authenticated;
