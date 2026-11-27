-- D-087: phones that receive push reminders (Firebase Cloud Messaging).
--
-- One row per app install. The token is Firebase's address for that install; it is not a secret
-- that grants access to anything, but it is personal data, so rows are private to their owner
-- and removed with the account.

create table public.device_tokens (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references public.users (id) on delete cascade,
  token         text not null unique check (length(token) between 20 and 4096),
  platform      text not null check (platform in ('android', 'ios', 'web')),
  created_at    timestamptz not null default now(),
  last_seen_at  timestamptz not null default now()
);
create index device_tokens_user_idx on public.device_tokens (user_id);

alter table public.device_tokens enable row level security;

create policy device_tokens_all on public.device_tokens for all to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

-- Same rule as every other personal table once an authenticator app is enrolled (D-044).
create policy device_tokens_mfa on public.device_tokens as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());

grant select, insert, update, delete on public.device_tokens to authenticated;

-- When someone signs in to a different account on the same phone, the phone's token moves to
-- the new account. RLS hides the old owner's row, so this (security definer) removes it first.
-- Tokens are long random strings issued by Firebase; knowing one only lets you stop reminders
-- to that phone, which the phone itself is doing anyway by re-registering.
create or replace function public.claim_device_token(p_token text)
returns void language sql security definer set search_path = public as $$
  delete from public.device_tokens where token = p_token and user_id <> (select auth.uid());
$$;
revoke all on function public.claim_device_token(text) from public, anon;
grant execute on function public.claim_device_token(text) to authenticated;
