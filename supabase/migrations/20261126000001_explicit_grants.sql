-- Explicit table privileges for signed-in users.
--
-- The local Supabase CLI grants `authenticated` every privilege on new tables by default, and
-- the earlier migrations relied on that. Newer hosted projects do not, so every request failed
-- with "permission denied" before row-level security was even consulted. Privileges decide
-- which commands a role may run at all; the RLS policies in 20261125000002 still decide which
-- rows. Each grant below matches exactly the policies that exist for that table.

grant usage on schema public to authenticated;

-- users: read own row; update only language and consents (column grant in 0002).
grant select on public.users to authenticated;
grant update (language, consent_server_processing, consent_family_data, consent_updated_at)
  on public.users to authenticated;

-- people, documents: full CRUD on own rows (policies *_all).
grant select, insert, update, delete on public.people to authenticated;
grant select, insert, update, delete on public.documents to authenticated;

-- rules: read-only reference data.
grant select on public.rules to authenticated;

-- deadlines: read, and update (dismiss) own.
grant select, update on public.deadlines to authenticated;

-- plans: read own; written by the backend only.
grant select on public.plans to authenticated;

-- actions: read own; update only to approve or reject (policy limits the statuses).
grant select, update on public.actions to authenticated;

-- agent_runs, audit_log: read own; written by the backend and triggers only.
grant select on public.agent_runs to authenticated;
grant select on public.audit_log to authenticated;

-- Helpers used inside the policies, and the one-tap delete.
grant execute on function public.owns_person(uuid) to authenticated;
grant execute on function public.owns_document(uuid) to authenticated;
grant execute on function public.owns_plan(uuid) to authenticated;
grant execute on function public.delete_my_data() to authenticated;

-- Anonymous clients still get nothing.
revoke all on all tables in schema public from anon;
