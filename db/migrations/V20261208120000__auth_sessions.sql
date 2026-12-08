-- Login sessions: after a correct phone OTP the user stays "logged in" for 30 minutes
-- (OTP_TOKEN_TTL_SECONDS), across refreshes and new tabs, without another OTP.
--
-- The browser holds a random session key; only its keyed hash (HMAC-SHA256 with
-- OTP_TOKEN_SECRET) is stored here, so a copy of this table cannot be used to log in.
-- A session ends when it expires (expires_at) or is revoked (POST /auth/logout).
create table public.auth_sessions (
  id            uuid primary key default gen_random_uuid(),
  token_hash    text not null unique,
  phone         text not null check (phone ~ '^\+[1-9][0-9]{7,14}$'),
  client_id     uuid references public.clients (id) on delete cascade,  -- null until the client exists
  created_at    timestamptz not null default now(),
  expires_at    timestamptz not null,
  last_seen_at  timestamptz not null default now(),
  revoked_at    timestamptz,
  ip            inet,
  user_agent    text,
  constraint auth_sessions_expiry_after_creation check (expires_at > created_at)
);

create index auth_sessions_phone_idx   on public.auth_sessions (phone);
create index auth_sessions_expires_idx on public.auth_sessions (expires_at);

comment on table public.auth_sessions is
  'Phone-OTP login sessions. token_hash = HMAC of the browser''s key, never the key itself.';

-- Only the backend (service_role) reads or writes sessions. RLS on with no policies
-- means the browser keys (anon / authenticated) see nothing.
alter table public.auth_sessions enable row level security;
grant select, insert, update on public.auth_sessions to service_role;
