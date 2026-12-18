-- El modo de comercio «celular» (portal con firewall anti-bots: se factura desde el celular del cliente).
alter type modo_comercio add value if not exists 'celular';

-- Portales con firewall anti-bots (Autopista Chamapa, La Comer, Farmacias Guadalajara...): el cliente factura desde
-- la app con el portal abierto en su celular. Cuando el portal dice «Factura generada», la app marca el ticket.
-- Solo el dueño del ticket, solo tickets que el bot pasó al celular (datos.en_celular) y que aún no tienen factura.
create or replace function facturado_en_celular(p_id uuid, p_como text default 'auto')
returns text language plpgsql security definer set search_path = public as $$
begin
  perform set_config('app.quien', 'usuario', true);
  update tickets set estado = 'facturado', autorizado_en = coalesce(autorizado_en, now()),
         datos = datos || jsonb_build_object('facturado_en', 'celular', 'facturado_como', left(coalesce(p_como, 'auto'), 20)),
         mensaje = 'Facturada desde tu celular. El PDF y el XML te llegan al correo.'
   where id = p_id and user_id = auth.uid() and datos ? 'en_celular'
     and estado in ('requiere_usuario', 'manual', 'error')
     and not exists (select 1 from facturas f where f.ticket_id = p_id);
  if found then return 'facturado'; end if;
  return 'no_aplica';
end $$;

revoke all on function facturado_en_celular(uuid, text) from public, anon;
grant execute on function facturado_en_celular(uuid, text) to authenticated;
