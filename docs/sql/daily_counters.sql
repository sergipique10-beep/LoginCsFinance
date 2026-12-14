-- OBS-05: contadores diarios agregados (push enviadas por tipo, embudo de login).
-- Solo (día UTC, métrica, número): sin token, SteamID ni IP. Idempotente.
create table if not exists public.daily_counters (
  day    date    not null default (now() at time zone 'utc')::date,
  metric text    not null,
  count  bigint  not null default 0,
  primary key (day, metric)
);

alter table public.daily_counters enable row level security;
-- Sin políticas: solo la service key del backend lee y escribe.

create or replace function public.increment_daily_counter(p_metric text, p_by integer default 1)
returns void
language sql
security definer
set search_path = public
as $$
  insert into public.daily_counters (day, metric, count)
  values ((now() at time zone 'utc')::date, p_metric, p_by)
  on conflict (day, metric) do update set count = daily_counters.count + excluded.count;
$$;

revoke all on function public.increment_daily_counter(text, integer) from public, anon, authenticated;
grant execute on function public.increment_daily_counter(text, integer) to service_role;

-- Lectura para el informe de la prueba cerrada (OBS-04), por ventana:
--   select metric, sum(count) from public.daily_counters
--   where day between '<inicio>' and '<fin>' group by metric order by metric;
-- Métricas:
--   push_sent:{alert|url|home}, push_failed:{alert|url|home}
--   auth_started, auth_callback_ok, auth_callback_failed,
--   auth_completed, auth_token_failed, auth_review
