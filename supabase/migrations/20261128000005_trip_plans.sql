-- E-023: trip plans. Destination + dates -> document check (code), destination forecast,
-- day-by-day plan, packing and to-do list (worded by the planner model). A plan stays a draft
-- until the user approves it; "ask for changes" rewrites it (revision + 1).
--
-- Nothing here is booked or paid: Daftar never searches or books flights or hotels.

alter type public.agent_name add value if not exists 'trip_planner';

create table public.trip_plans (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references public.users (id) on delete cascade,
  destination   jsonb not null,          -- {name, region, country, country_code, latitude, longitude}
  depart        date not null,
  back          date not null,
  people        uuid[] not null default '{}',  -- who travels; empty = everyone
  purpose       text check (purpose is null or length(purpose) <= 120),
  status        text not null default 'draft' check (status in ('draft', 'approved')),
  verdict       text not null check (verdict in ('stop', 'warn', 'ok')),
  findings      jsonb not null default '[]'::jsonb,  -- document check, from code, with sources
  weather       jsonb not null default '{}'::jsonb,  -- forecast for the trip days (or when it comes)
  plan          jsonb not null default '{}'::jsonb,  -- summary, days, packing, todos
  worded_by     text not null default 'code' check (worded_by in ('model', 'code')),
  feedback      text check (feedback is null or length(feedback) <= 300),
  revision      integer not null default 1 check (revision > 0),
  approved_at   timestamptz,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  constraint trip_back_after_depart check (back >= depart),
  constraint trip_approved_has_time check (status <> 'approved' or approved_at is not null)
);
create index trip_plans_user_idx on public.trip_plans (user_id, depart);
create trigger trip_plans_updated_at before update on public.trip_plans
  for each row execute function public.set_updated_at();

alter table public.trip_plans enable row level security;

create policy trip_plans_all on public.trip_plans for all to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

create policy trip_plans_mfa on public.trip_plans as restrictive for all to authenticated
  using (public.mfa_ok()) with check (public.mfa_ok());

grant select, insert, update, delete on public.trip_plans to authenticated;

-- Audit like the other personal tables (Activity: "Daftar drafted a trip plan", "You approved
-- the trip plan"). Same function as 20261125000001_init.sql with trip_plans added.
create or replace function public.audit_row()
returns trigger language plpgsql security definer set search_path = public as $$
declare
  rec       record := coalesce(new, old);
  owner_id  uuid;
  changed   jsonb := '{}'::jsonb;
begin
  owner_id := case tg_table_name
    when 'people'     then (to_jsonb(rec) ->> 'owner_user_id')::uuid
    when 'documents'  then (select p.owner_user_id from public.people p
                            where p.id = (to_jsonb(rec) ->> 'person_id')::uuid)
    when 'actions'    then (select pl.user_id from public.plans pl
                            where pl.id = (to_jsonb(rec) ->> 'plan_id')::uuid)
    when 'plans'      then (to_jsonb(rec) ->> 'user_id')::uuid
    when 'trip_plans' then (to_jsonb(rec) ->> 'user_id')::uuid
    when 'users'      then rec.id
  end;

  if tg_op = 'UPDATE' then
    select coalesce(jsonb_agg(key), '[]'::jsonb) into changed
    from jsonb_each(to_jsonb(new)) n
    where n.value is distinct from (to_jsonb(old) -> n.key) and n.key <> 'updated_at';
    changed := jsonb_build_object('changed_columns', changed);
    if tg_table_name in ('actions', 'trip_plans')
       and (to_jsonb(new) ->> 'status') is distinct from (to_jsonb(old) ->> 'status') then
      changed := changed || jsonb_build_object('status_from', to_jsonb(old) ->> 'status',
                                               'status_to',   to_jsonb(new) ->> 'status');
    end if;
  end if;

  insert into public.audit_log (user_id, actor, action, target_table, target_id, details)
  values (owner_id,
          coalesce(nullif(current_setting('app.actor', true), ''), 'user'),
          lower(tg_op), tg_table_name, rec.id, changed);
  return null;
end $$;

create trigger audit_trip_plans after insert or update or delete on public.trip_plans
  for each row execute function public.audit_row();
