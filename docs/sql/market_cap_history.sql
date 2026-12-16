-- Índice de mercado horario (lo escribe el worker, job compute_index; lo leen /market/index y /market/cap-history).
-- Idempotente. Proyecto Supabase `cs-finance`.
--
-- COST-21: la tabla se creó a mano en la era de steamwebapi y nunca tuvo DDL versionado. El corte de COST-06
-- (cost06_cutover.sql) apuntó el worker aquí sin añadir `sold24h`, que solo existía en market_cap_history_own:
-- desde el 2026-12-07 15:00 UTC cada upsert daba PGRST204 y el índice quedó congelado.
-- Las columnas deben ser un superconjunto de las del punto de compute_index (lo comprueba
-- tests/test_worker_rankings.py::test_compute_index_escribe_columnas_del_ddl).

create table if not exists public.market_cap_history (
    ts                 timestamptz primary key,
    priceindex         double precision,
    realpriceindex     double precision,
    buyorderpriceindex double precision,
    turnover24h        double precision,
    sold24h            integer
);
alter table public.market_cap_history enable row level security;   -- sin políticas: solo service_role

alter table public.market_cap_history add column if not exists sold24h integer;

-- Rellena sold24h de los puntos que el cutover copió de la serie propia (sin pisar valores ya escritos).
update public.market_cap_history m
   set sold24h = o.sold24h
  from public.market_cap_history_own o
 where o.ts = m.ts and m.sold24h is null and o.sold24h is not null;

-- PostgREST cachea el esquema: sin recargarlo, el siguiente upsert puede seguir dando PGRST204.
notify pgrst, 'reload schema';
