-- Parrot Software: un solo comercio para todos los restaurantes que facturan en facturacion.parrot.rest
insert into comercios (clave, nombre, rfcs, alias, receta, modo, dominio, plazo, nota)
values ('parrot', 'Restaurante (Parrot)', '{}', '{}', 'parrot', 'auto', 'facturacion.parrot.rest',
        '{"tipo":"mes"}', 'Portal Parrot: /billing/<restaurante>/<código de facturación>. Solo el mismo mes de consumo.')
on conflict (clave) do update set receta = excluded.receta, dominio = excluded.dominio, modo = excluded.modo, activo = true;
