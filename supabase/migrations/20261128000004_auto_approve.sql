-- E-020: the user may let simple, private steps go ahead without asking each time.
-- Only reminders (on their own phone), checklists and calendar entries (their own calendar).
-- Messages to anyone else, anything that costs money and sharing documents always ask:
-- the check below makes that a database rule, not only a code rule.
alter table public.users
  add column auto_approve text[] not null default '{}'
  constraint auto_approve_private_only
  check (auto_approve <@ array['reminder', 'checklist', 'calendar_event']::text[]);

-- Users may change this setting on their own row (column-level grant, like language and consents).
grant update (auto_approve) on public.users to authenticated;
