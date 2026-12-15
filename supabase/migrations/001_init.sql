-- Anchorline pilot schema (own schema; must be added to PostgREST exposed schemas).
-- Service-role only: RLS on, no policies (dashboard reads via server API).
create schema if not exists anchorline;
set search_path = anchorline;

create table if not exists articles (
  id uuid primary key default gen_random_uuid(),
  source text not null,                 -- e.g. alpaca:benzinga, finnhub:Reuters, edgar:8-K
  ticker text,
  headline text not null,
  summary text,
  url text not null,
  url_status int,
  url_checked_at timestamptz,
  published_at timestamptz,
  dedupe_hash text not null unique,
  cat_score numeric default 0,
  status text not null default 'new',   -- new|filtered|candidate|scored|traded|skipped
  reason text,
  decision jsonb,
  created_at timestamptz default now()
);
create index if not exists articles_created on articles(created_at desc);

create table if not exists source_trust (
  source text primary key,
  trust numeric not null default 0.5,
  wins int default 0, losses int default 0, trades int default 0,
  updated_at timestamptz default now()
);

create table if not exists trades (
  id uuid primary key default gen_random_uuid(),
  ticker text not null,
  article_id uuid not null references articles(id),
  source text, source_url text not null,
  rationale text not null,
  confidence numeric,
  status text not null default 'pending',  -- pending|open|closed|failed
  qty numeric, entry_price numeric, entry_at timestamptz, entry_day date,
  exit_price numeric, exit_at timestamptz, exit_reason text,
  pnl numeric, pnl_pct numeric,
  client_order_id text not null unique,
  exit_client_order_id text,
  created_at timestamptz default now()
);
create index if not exists trades_status on trades(status);

create table if not exists positions (
  ticker text primary key, qty numeric, avg_entry numeric, market_value numeric, updated_at timestamptz default now()
);

create table if not exists account_snapshots (
  id bigserial primary key, ts timestamptz default now(),
  equity numeric, cash numeric, buying_power numeric, last_equity numeric
);
create index if not exists snap_ts on account_snapshots(ts desc);

create table if not exists overrides (
  id uuid primary key default gen_random_uuid(),
  message_id text not null unique,
  received_at timestamptz default now(),
  sender text, auth_detail text,
  subject text, body text,
  parsed jsonb,
  status text not null,                 -- applied|rejected|quarantined
  reason text
);

create table if not exists active_rules (
  key text primary key, value jsonb not null, override_id uuid, updated_at timestamptz default now()
);

create table if not exists llm_usage (
  id bigserial primary key, ts timestamptz default now(),
  kind text, model text, tokens_in int, tokens_out int, cost_usd numeric
);
create index if not exists llm_ts on llm_usage(ts desc);

create table if not exists api_usage (
  day date not null, provider text not null, calls int not null default 0,
  primary key (day, provider)
);

create table if not exists heartbeats (
  id bigserial primary key, ts timestamptz default now(), ok boolean, note text
);

create table if not exists reports (
  day date primary key, sent_at timestamptz default now(), subject text, body text
);

create table if not exists state (key text primary key, value jsonb, updated_at timestamptz default now());
create table if not exists cooldowns (ticker text primary key, until_ts timestamptz not null);

do $$ declare t text; begin
  foreach t in array array['articles','source_trust','trades','positions','account_snapshots','overrides',
    'active_rules','llm_usage','api_usage','heartbeats','reports','state','cooldowns'] loop
    execute format('alter table anchorline.%I enable row level security', t);
  end loop; end $$;

grant usage on schema anchorline to service_role;
grant all on all tables in schema anchorline to service_role;
grant all on all sequences in schema anchorline to service_role;
alter default privileges in schema anchorline grant all on tables to service_role;
alter default privileges in schema anchorline grant all on sequences to service_role;
