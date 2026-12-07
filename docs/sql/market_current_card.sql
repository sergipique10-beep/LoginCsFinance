-- Tarjeta completa por ítem en market_current (COST-06, decisión D1). Correr en el SQL editor del
-- proyecto Supabase `cs-finance` (o con apply_migration). Idempotente.
--
-- La escribe el worker del VPS (job compute_rankings, cada 15 min), solo las tarjetas que cambian
-- (sha256 en Valkey, clave mk:cardhash). Es el dict de worker/adapters/own_card.card(): deltas de
-- 24 h / 7 d / 30 d, ventas, imagen y rareza, con las mismas claves que consume `_to_row`.
-- Render no llega a la Timescale del VPS y market_current no tiene deltas: sin esta columna, la
-- búsqueda y el inventario en modo PRICE_SOURCE=own saldrían con las píldoras en «N/A».
--
-- Una fila sin `card` (compute_rankings aún no ha pasado) sirve precio sin deltas, nunca un 500.
-- La tabla ya tiene RLS activa sin políticas (market_current.sql): la columna la hereda.

alter table public.market_current add column if not exists card jsonb;
