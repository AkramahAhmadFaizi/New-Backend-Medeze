-- Email + Google Meet for confirmed sessions (new backend owns these now).
--   sessions.meeting_link already exists (baseline): it holds the Meet URL.
--   sessions.google_event_id lets us move/delete the Calendar event later.
--   email_log: one row per email, unique idempotency_key => never sent twice.
--   email_suppressions: addresses that bounced / complained; we stop sending to them.

alter table public.sessions
  add column google_event_id text;

create table public.email_log (
  id                  uuid primary key default gen_random_uuid(),
  session_id          uuid references public.sessions(id) on delete set null,
  kind                text not null,        -- booked | receipt | reminder_24h | reminder_1h
  audience            text not null check (audience in ('client', 'therapist')),
  recipient           text not null,
  idempotency_key     text not null unique, -- session:<id>:<kind>:<audience>
  provider_message_id text,
  status              text not null default 'queued'
                      check (status in ('queued','sent','scheduled','delivered',
                                        'bounced','complained','suppressed','failed')),
  error               text,
  scheduled_for       timestamptz,
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now()
);

create index idx_email_log_session on public.email_log (session_id);
create index idx_email_log_provider_id on public.email_log (provider_message_id);

create trigger trg_email_log_updated
before update on public.email_log
for each row execute function public.set_updated_at();

create table public.email_suppressions (
  email      text primary key,
  reason     text not null,
  created_at timestamptz not null default now()
);

alter table public.email_log enable row level security;
alter table public.email_suppressions enable row level security;

grant select, insert, update on public.email_log          to service_role;
grant select, insert, update on public.email_suppressions to service_role;
