-- COST-06 B8, steps 3 y 3b: pasar a las tablas que lee Render lo que el worker escribió en las *_own.
-- Idempotente y en una transacción. Se ejecuta con permiso de Marc, justo antes del step 4 (.env del VPS):
-- entre este script y el step 4 el worker sigue escribiendo solo en las *_own.

begin;

-- Copia de seguridad: el upsert de abajo sobrescribe ~9 900 días que venían de steamwebapi (D4).
-- RLS activa sin políticas, como toda tabla nueva. Borrarla 30 días después de cerrar COST-06.
create table if not exists public.precios_historicos_bak_20261207 as table public.precios_historicos;
alter table public.precios_historicos_bak_20261207 enable row level security;

-- Step 3: histórico por skin. Todos los nombres de la _own están en tracked_skins (FK comprobada el 2026-12-07).
insert into public.precios_historicos (market_hash_name, date, price, volume, source)
select market_hash_name, date, price, volume, source
from public.precios_historicos_own
on conflict (market_hash_name, date) do update
  set price = excluded.price, volume = excluded.volume, source = excluded.source;

-- Step 3b: hueco del índice. steamwebapi dejó de escribir el 2026-12-02 01:00 UTC. Los puntos propios posteriores se
-- reescalan por swa/own en ese punto, un factor por serie, para que la gráfica no tenga escalón. El ancla va fija:
-- tras la primera ejecución max(ts) ya no es el punto de steamwebapi. buyorderpriceindex queda null porque la fuente
-- propia no lo calcula.
with ancla as (
  select s.ts,
         s.priceindex / o.priceindex         as k_pi,
         s.realpriceindex / o.realpriceindex as k_rpi
  from public.market_cap_history s
  join public.market_cap_history_own o using (ts)
  where s.ts = '2026-12-02 01:00:00+00'
)
insert into public.market_cap_history (ts, priceindex, realpriceindex, buyorderpriceindex, turnover24h)
select o.ts, o.priceindex * a.k_pi, o.realpriceindex * a.k_rpi, null, o.turnover24h
from public.market_cap_history_own o, ancla a
where o.ts > a.ts
on conflict (ts) do nothing;

commit;
