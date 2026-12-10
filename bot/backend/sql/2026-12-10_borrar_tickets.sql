-- El usuario puede borrar cualquier ticket suyo que el bot no esté trabajando y que no tenga factura
drop policy if exists ticket_borrar on tickets;
create policy ticket_borrar on tickets for delete using (
  user_id = (select auth.uid())
  and estado in ('subido','leido','en_cola','listo','requiere_usuario','rechazado','manual','error','vencido')
  and tomado_por is null
  and not exists (select 1 from facturas f where f.ticket_id = tickets.id));
