-- OBS-05: contadores diarios agregados (push enviadas por tipo, embudo de login).
-- Solo (día UTC, métrica, número): sin token, SteamID ni IP. Idempotente.
-- El backend acumula en memoria y llama a increment_daily_counters una vez cada
-- 15 min con todo el lote: egress acotado (≤ 96 llamadas/día de ~1 KB).
create table if not exists public.daily_counters (
  day    date    not null default (now() at time zone 'utc')::date,
  metric text    not null,
  count  bigint  not null default 0,
  primary key (day, metric)
);

alter table public.daily_counters enable row level security;
-- Sin políticas: solo la service key del backend lee y escribe.

-- p_counts: {"auth_started": 3, "push_sent:alert": 12, ...}. Devuelve void: respuesta vacía.
create or replace function public.increment_daily_counters(p_counts jsonb)
returns void
language sql
security definer
set search_path = public
as $$
  insert into public.daily_counters (day, metric, count)
  select (now() at time zone 'utc')::date, key, value::bigint
  from jsonb_each_text(p_counts)
  where value::bigint > 0
  on conflict (day, metric) do update set count = daily_counters.count + excluded.count;
$$;

revoke all on function public.increment_daily_counters(jsonb) from public, anon, authenticated;
grant execute on function public.increment_daily_counters(jsonb) to service_role;

-- Lectura para el informe de la prueba cerrada (OBS-04), por ventana:
--   select metric, sum(count) from public.daily_counters
--   where day between '<inicio>' and '<fin>' group by metric order by metric;
-- Métricas:
--   push_sent:{alert|url|home}, push_failed:{alert|url|home}
--   auth_started, auth_callback_ok, auth_callback_failed,
--   auth_completed, auth_token_failed, auth_review
