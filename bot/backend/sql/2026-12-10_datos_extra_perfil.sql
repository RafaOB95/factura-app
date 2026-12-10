-- Datos del cliente que algunos portales piden (domicilio, teléfono...). Se preguntan una vez y se reutilizan
-- en cualquier portal: {"calle": "...", "num_ext": "...", "colonia": "...", "municipio": "...", "estado": "..."}
alter table perfiles_fiscales add column if not exists datos_extra jsonb not null default '{}'::jsonb;
