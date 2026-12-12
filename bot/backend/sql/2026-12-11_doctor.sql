-- Doctor (sesiones de Claude Code cuando el bot no pudo solo) y vigilante (aviso si el bot deja de latir)
create table if not exists doctor_sesiones (
  id bigserial primary key,
  creado timestamptz not null default now(),
  terminado timestamptz,
  ticket_id uuid unique references tickets(id) on delete cascade,
  motivo text,
  estado text not null default 'corriendo',   -- corriendo | pr | sin_cambios | pruebas_fallan | sin_pr | error
  resumen text,
  pr_url text
);
alter table doctor_sesiones enable row level security;

create table if not exists latidos (host text primary key, visto timestamptz not null default now());
alter table latidos enable row level security;

create table if not exists app_config (clave text primary key, valor text);
alter table app_config enable row level security;

create extension if not exists pg_net;
create extension if not exists pg_cron;

create or replace function vigilar_bot() returns void language plpgsql security definer set search_path = public as $$
declare
  ultimo timestamptz := (select max(visto) from latidos);
  tema text := (select valor from app_config where clave = 'ntfy_topic');
  avisado timestamptz := (select valor::timestamptz from app_config where clave = 'aviso_bot_caido');
begin
  if tema is null or ultimo is null then return; end if;
  if ultimo < now() - interval '15 minutes' then
    if avisado is null or avisado < now() - interval '2 hours' then
      perform net.http_post(url := 'https://ntfy.sh/',
        body := jsonb_build_object('topic', tema, 'priority', 5, 'tags', jsonb_build_array('warning'),
                                   'title', 'El bot de facturas no responde',
                                   'message', 'Última señal: ' || to_char(ultimo at time zone 'America/Mexico_City', 'DD/MM HH24:MI')
                                              || '. Revisa el servidor en AWS Lightsail.'),
        headers := '{"Content-Type": "application/json"}'::jsonb);
      insert into app_config values ('aviso_bot_caido', now()::text)
        on conflict (clave) do update set valor = excluded.valor;
    end if;
  elsif avisado is not null then
    delete from app_config where clave = 'aviso_bot_caido';   -- volvió: el próximo apagón vuelve a avisar
  end if;
end $$;

select cron.unschedule('vigilar-bot') where exists (select 1 from cron.job where jobname = 'vigilar-bot');
select cron.schedule('vigilar-bot', '*/5 * * * *', 'select vigilar_bot()');
