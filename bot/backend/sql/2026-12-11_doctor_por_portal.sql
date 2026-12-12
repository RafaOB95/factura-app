-- Una sesión del doctor por portal con problema (no por ticket)
alter table doctor_sesiones add column if not exists portal text;
create index if not exists ix_doctor_portal on doctor_sesiones (portal, creado desc);
