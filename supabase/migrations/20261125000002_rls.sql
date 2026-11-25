-- Daftar: row-level security on every table.
-- Clients (anon/authenticated) see only their own rows. The backend uses the service role,
-- which bypasses RLS, for the Watcher's cross-user daily check and for agent_runs writes.

alter table public.users      enable row level security;
alter table public.people     enable row level security;
alter table public.documents  enable row level security;
alter table public.rules      enable row level security;
alter table public.deadlines  enable row level security;
alter table public.plans      enable row level security;
alter table public.actions    enable row level security;
alter table public.agent_runs enable row level security;
alter table public.audit_log  enable row level security;

-- Ownership helpers. security definer so policies do not recurse through RLS on people/plans.
create or replace function public.owns_person(p_person_id uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.people where id = p_person_id and owner_user_id = auth.uid());
$$;

create or replace function public.owns_document(p_document_id uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from public.documents d join public.people p on p.id = d.person_id
    where d.id = p_document_id and p.owner_user_id = auth.uid());
$$;

create or replace function public.owns_plan(p_plan_id uuid)
returns boolean language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.plans where id = p_plan_id and user_id = auth.uid());
$$;

-- users -----------------------------------------------------------------------
create policy users_select on public.users for select to authenticated using (id = (select auth.uid()));
create policy users_update on public.users for update to authenticated
  using (id = (select auth.uid())) with check (id = (select auth.uid()));
-- Clients may change only their language and consents (not the judge flag).
-- A column-level revoke is ignored while a table-level grant exists, so revoke the table grant first.
revoke update on public.users from authenticated;
grant update (language, consent_server_processing, consent_family_data, consent_updated_at)
  on public.users to authenticated;

-- people ----------------------------------------------------------------------
create policy people_all on public.people for all to authenticated
  using (owner_user_id = (select auth.uid()))
  with check (
    owner_user_id = (select auth.uid())
    -- Adding a family member needs the family-data consent (Agent Card approval point).
    and (relation = 'self'
         or exists (select 1 from public.users u where u.id = (select auth.uid()) and u.consent_family_data))
  );

-- documents -------------------------------------------------------------------
create policy documents_all on public.documents for all to authenticated
  using (public.owns_person(person_id))
  with check (
    public.owns_person(person_id)
    -- Server storage needs the privacy consent.
    and (stored_on = 'device'
         or exists (select 1 from public.users u where u.id = (select auth.uid()) and u.consent_server_processing))
  );

-- rules: read-only reference data --------------------------------------------
create policy rules_read on public.rules for select to authenticated using (true);

-- deadlines: written by the Planner (service role); clients read and dismiss ----
create policy deadlines_select on public.deadlines for select to authenticated
  using (public.owns_document(document_id));
create policy deadlines_update on public.deadlines for update to authenticated
  using (public.owns_document(document_id)) with check (public.owns_document(document_id));

-- plans: written by the Planner; clients read ----------------------------------
create policy plans_select on public.plans for select to authenticated using (user_id = (select auth.uid()));

-- actions: clients read and approve/edit/reject; only the Doer marks done ------
create policy actions_select on public.actions for select to authenticated using (public.owns_plan(plan_id));
create policy actions_update on public.actions for update to authenticated
  using (public.owns_plan(plan_id) and status in ('proposed', 'approved'))
  with check (public.owns_plan(plan_id) and status in ('proposed', 'approved', 'rejected'));

-- agent_runs / audit_log: read own, never write from a client ------------------
create policy agent_runs_select on public.agent_runs for select to authenticated using (user_id = (select auth.uid()));
create policy audit_log_select  on public.audit_log  for select to authenticated using (user_id = (select auth.uid()));

-- Anonymous clients get nothing.
revoke all on all tables in schema public from anon;

-- ---------------------------------------------------------------------------
-- One-tap delete (database part). The backend also purges storage objects.
-- ---------------------------------------------------------------------------
create or replace function public.delete_my_data()
returns void language plpgsql security definer set search_path = public as $$
declare uid uuid := auth.uid();
begin
  if uid is null then raise exception 'not signed in'; end if;
  insert into public.audit_log (user_id, actor, action, target_table, target_id)
  values (uid, 'user', 'delete_all', 'users', uid);
  delete from public.users where id = uid;  -- cascades to people, documents, deadlines, plans, actions, agent_runs
end $$;
revoke all on function public.delete_my_data() from public, anon;
grant execute on function public.delete_my_data() to authenticated;
