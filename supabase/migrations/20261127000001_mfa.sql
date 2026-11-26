-- D-044: once a user has a verified authenticator app (TOTP), their data needs an aal2 session.
--
-- A session is aal1 after a password sign-in and aal2 after the six-digit code. Users without a
-- verified factor keep working at aal1. The rule lives in the database as RESTRICTIVE policies
-- (Supabase's recommended pattern), so it holds for the API and for any direct Supabase call:
-- restrictive policies are ANDed with the existing permissive ones in 20261125000002.

create or replace function public.mfa_ok()
returns boolean language sql stable security definer set search_path = '' as $$
  select coalesce(auth.jwt() ->> 'aal', 'aal1') = 'aal2'
      or not exists (
           select 1 from auth.mfa_factors f
           where f.user_id = auth.uid() and f.status = 'verified'
         );
$$;
revoke all on function public.mfa_ok() from public, anon;
grant execute on function public.mfa_ok() to authenticated;

-- rules is shared reference data with no personal rows, so it is left out.
create policy users_mfa      on public.users      as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy people_mfa     on public.people     as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy documents_mfa  on public.documents  as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy deadlines_mfa  on public.deadlines  as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy plans_mfa      on public.plans      as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy actions_mfa    on public.actions    as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy agent_runs_mfa on public.agent_runs as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());
create policy audit_log_mfa  on public.audit_log  as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());

-- Document files: same rule for the private bucket; other buckets are untouched.
do $$
begin
  execute $p$
    create policy documents_mfa on storage.objects as restrictive for all to authenticated
    using (bucket_id <> 'documents' or public.mfa_ok())
    with check (bucket_id <> 'documents' or public.mfa_ok())
  $p$;
end $$;

-- delete_my_data is security definer (RLS does not apply inside it), so it checks itself.
create or replace function public.delete_my_data()
returns void language plpgsql security definer set search_path = public as $$
declare uid uuid := auth.uid();
begin
  if uid is null then raise exception 'not signed in'; end if;
  if not public.mfa_ok() then
    raise exception 'enter your authenticator code first' using errcode = '42501';
  end if;
  insert into public.audit_log (user_id, actor, action, target_table, target_id)
  values (uid, 'user', 'delete_all', 'users', uid);
  delete from public.users where id = uid;  -- cascades to people, documents, deadlines, plans, actions, agent_runs
end $$;
revoke all on function public.delete_my_data() from public, anon;
grant execute on function public.delete_my_data() to authenticated;
