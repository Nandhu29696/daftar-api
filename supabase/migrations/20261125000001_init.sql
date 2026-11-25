-- Daftar: core schema
-- Tables follow Daftar.md §3 "Data model". One addition: `plans`, which `actions.plan_id` points to.
-- RLS lives in the next migration; nothing here is readable by clients until then.

-- ---------------------------------------------------------------------------
-- Enums
-- ---------------------------------------------------------------------------
create type public.doc_type as enum (
  'emirates_id',
  'residence_visa',
  'tenancy_contract',
  'health_insurance',
  'passport',
  'vehicle_registration',
  'driving_licence',
  'other'
);

create type public.doc_status as enum ('needs_confirmation', 'confirmed', 'conflict', 'archived');
create type public.doc_source as enum ('photo', 'pdf', 'email', 'sample');
create type public.storage_location as enum ('device', 'server');
create type public.deadline_status as enum ('upcoming', 'in_window', 'overdue', 'done', 'dismissed');
create type public.plan_status as enum ('draft', 'proposed', 'approved', 'superseded');
create type public.action_kind as enum ('calendar_event', 'checklist', 'draft_message', 'reminder');
create type public.action_status as enum ('proposed', 'approved', 'rejected', 'done', 'failed');
create type public.agent_name as enum ('reader', 'planner', 'watcher', 'doer');
create type public.run_outcome as enum ('ok', 'asked_user', 'declined', 'retried', 'error');

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------
create or replace function public.set_updated_at()
returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;

-- ---------------------------------------------------------------------------
-- users: one row per auth user. Language and privacy choices.
-- ---------------------------------------------------------------------------
create table public.users (
  id                         uuid primary key references auth.users (id) on delete cascade,
  language                   text not null default 'en' check (language in ('en', 'ar')),
  consent_server_processing  boolean not null default false,  -- send documents to the server model
  consent_family_data        boolean not null default false,  -- store family members' documents
  consent_updated_at         timestamptz,
  is_judge_account           boolean not null default false,  -- judge env: sample documents only
  created_at                 timestamptz not null default now(),
  updated_at                 timestamptz not null default now()
);
create trigger users_updated_at before update on public.users
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- people: the user and their family members.
-- ---------------------------------------------------------------------------
create table public.people (
  id             uuid primary key default gen_random_uuid(),
  owner_user_id  uuid not null references public.users (id) on delete cascade,
  name           text not null,
  relation       text not null default 'self'
                 check (relation in ('self', 'spouse', 'child', 'parent', 'domestic_worker', 'other')),
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now()
);
create unique index people_one_self_per_user on public.people (owner_user_id) where relation = 'self';
create index people_owner_idx on public.people (owner_user_id);
create trigger people_updated_at before update on public.people
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- documents: Reader output.
-- fields      = extracted values, e.g. {"id_number": "...", "name_en": "...", "name_ar": "..."}
-- confidence  = per-field scores 0..1, e.g. {"expiry_date": 0.93}
-- expiry_date / issue_date are copied out of fields once confirmed so the Watcher can index them.
-- ---------------------------------------------------------------------------
create table public.documents (
  id               uuid primary key default gen_random_uuid(),
  person_id        uuid not null references public.people (id) on delete cascade,
  type             public.doc_type not null,
  fields           jsonb not null default '{}'::jsonb,
  confidence       jsonb not null default '{}'::jsonb,
  min_confidence   numeric(4, 3) check (min_confidence between 0 and 1),
  issue_date       date,
  expiry_date      date,
  status           public.doc_status not null default 'needs_confirmation',
  source           public.doc_source not null,
  stored_on        public.storage_location not null default 'device',
  storage_path     text,              -- object path in the private bucket when stored_on = 'server'
  is_sample        boolean not null default false,
  confirmed_at     timestamptz,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  -- A document only counts as confirmed with an expiry date (unknown types must ask for one).
  constraint confirmed_needs_expiry check (status <> 'confirmed' or expiry_date is not null),
  constraint server_needs_path check (stored_on <> 'server' or storage_path is not null)
);
create index documents_person_idx on public.documents (person_id);
create index documents_expiry_idx on public.documents (expiry_date) where status = 'confirmed';
create trigger documents_updated_at before update on public.documents
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- rules: dependency map, maintained by hand. Read-only for clients.
-- depends_on: document types that must be valid before this one can be renewed.
-- min_validity_days: how long THIS document must still be valid when another renewal depends on it
--                    (e.g. passport: 180 days for a visa renewal).
-- ---------------------------------------------------------------------------
create table public.rules (
  id                  uuid primary key default gen_random_uuid(),
  emirate             text not null default 'ALL'
                      check (emirate in ('ALL', 'AUH', 'DXB', 'SHJ', 'AJM', 'UAQ', 'RAK', 'FUJ')),
  doc_type            public.doc_type not null,
  depends_on          public.doc_type[] not null default '{}',
  renew_window_days   integer not null check (renew_window_days between 0 and 365),
  min_validity_days   integer not null default 0 check (min_validity_days >= 0),
  grace_days          integer not null default 0 check (grace_days >= 0),
  notes               text,
  source_url          text,
  verified            boolean not null default false,  -- false → shown to users as [Simulated]
  verified_at         timestamptz,
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now(),
  unique (emirate, doc_type),
  constraint verified_needs_source check (not verified or source_url is not null)
);
create trigger rules_updated_at before update on public.rules
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- deadlines: what the Watcher checks daily.
-- ---------------------------------------------------------------------------
create table public.deadlines (
  id               uuid primary key default gen_random_uuid(),
  document_id      uuid not null references public.documents (id) on delete cascade,
  due_date         date not null,
  window_start     date not null,
  status           public.deadline_status not null default 'upcoming',
  last_checked_at  timestamptz,
  notified_at      timestamptz,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  unique (document_id, due_date),
  constraint window_before_due check (window_start <= due_date)
);
create index deadlines_watch_idx on public.deadlines (window_start)
  where status in ('upcoming', 'in_window');
create trigger deadlines_updated_at before update on public.deadlines
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- plans: one ordered renewal plan per Planner run. A new plan supersedes the last.
-- thread_id ties the plan to its LangGraph checkpoint (approval = graph interrupt).
-- ---------------------------------------------------------------------------
create table public.plans (
  id           uuid primary key default gen_random_uuid(),
  user_id      uuid not null references public.users (id) on delete cascade,
  status       public.plan_status not null default 'draft',
  summary      text,
  thread_id    text,
  created_at   timestamptz not null default now(),
  approved_at  timestamptz,
  updated_at   timestamptz not null default now()
);
create unique index plans_one_active_per_user on public.plans (user_id)
  where status in ('proposed', 'approved');
create trigger plans_updated_at before update on public.plans
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- actions: nothing runs unless approved. Enforced by constraint, not only by code.
-- ---------------------------------------------------------------------------
create table public.actions (
  id             uuid primary key default gen_random_uuid(),
  plan_id        uuid not null references public.plans (id) on delete cascade,
  deadline_id    uuid references public.deadlines (id) on delete set null,
  step_order     integer not null check (step_order > 0),
  kind           public.action_kind not null,
  title          text not null,
  payload        jsonb not null default '{}'::jsonb,  -- event times, checklist items, draft text
  status         public.action_status not null default 'proposed',
  approved_at    timestamptz,
  rejected_at    timestamptz,
  executed_at    timestamptz,
  error          text,
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now(),
  unique (plan_id, step_order),
  constraint approved_has_time check (status not in ('approved', 'done', 'failed') or approved_at is not null),
  constraint done_has_time     check (status <> 'done' or executed_at is not null),
  constraint rejected_has_time check (status <> 'rejected' or rejected_at is not null)
);
create index actions_plan_idx on public.actions (plan_id);
create trigger actions_updated_at before update on public.actions
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- agent_runs: metrics (Slide 6). Written by the backend with the service role.
-- ---------------------------------------------------------------------------
create table public.agent_runs (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid references public.users (id) on delete cascade,
  agent       public.agent_name not null,
  trace_id    text,             -- Langfuse trace id
  model       text,
  tokens_in   integer not null default 0 check (tokens_in >= 0),
  tokens_out  integer not null default 0 check (tokens_out >= 0),
  cost_aed    numeric(10, 4) not null default 0 check (cost_aed >= 0),
  latency_ms  integer check (latency_ms >= 0),
  outcome     public.run_outcome not null,
  created_at  timestamptz not null default now()
);
create index agent_runs_user_idx on public.agent_runs (user_id, created_at desc);
create index agent_runs_agent_idx on public.agent_runs (agent, created_at desc);

-- ---------------------------------------------------------------------------
-- audit_log: append-only safety evidence. Filled by triggers.
-- ---------------------------------------------------------------------------
create table public.audit_log (
  id           bigint generated always as identity primary key,
  user_id      uuid,          -- owner of the row; kept after deletion for evidence
  actor        text not null, -- 'user', 'agent:doer', 'system', ...
  action       text not null, -- 'insert', 'update', 'delete', 'approve', ...
  target_table text not null,
  target_id    uuid,
  details      jsonb not null default '{}'::jsonb,
  created_at   timestamptz not null default now()
);
create index audit_log_user_idx on public.audit_log (user_id, created_at desc);

create or replace function public.prevent_audit_changes()
returns trigger language plpgsql as $$
begin
  raise exception 'audit_log is append-only';
end $$;
create trigger audit_log_append_only before update or delete on public.audit_log
  for each row execute function public.prevent_audit_changes();

-- Generic audit trigger. Actor comes from the `app.actor` setting the backend sets per request,
-- falling back to 'user' when a client writes through PostgREST.
-- Field values are not copied in: IDs and names must stay out of the log.
create or replace function public.audit_row()
returns trigger language plpgsql security definer set search_path = public as $$
declare
  rec       record := coalesce(new, old);
  owner_id  uuid;
  changed   jsonb := '{}'::jsonb;
begin
  -- Go through jsonb: PL/pgSQL rejects rec.<field> when the row type lacks that field,
  -- even inside a CASE branch that is not taken.
  owner_id := case tg_table_name
    when 'people'    then (to_jsonb(rec) ->> 'owner_user_id')::uuid
    when 'documents' then (select p.owner_user_id from public.people p
                           where p.id = (to_jsonb(rec) ->> 'person_id')::uuid)
    when 'actions'   then (select pl.user_id from public.plans pl
                           where pl.id = (to_jsonb(rec) ->> 'plan_id')::uuid)
    when 'plans'     then (to_jsonb(rec) ->> 'user_id')::uuid
    when 'users'     then rec.id
  end;

  if tg_op = 'UPDATE' then
    select coalesce(jsonb_agg(key), '[]'::jsonb) into changed
    from jsonb_each(to_jsonb(new)) n
    where n.value is distinct from (to_jsonb(old) -> n.key) and n.key <> 'updated_at';
    changed := jsonb_build_object('changed_columns', changed);
    if tg_table_name = 'actions'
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

create trigger audit_people    after insert or update or delete on public.people    for each row execute function public.audit_row();
create trigger audit_documents after insert or update or delete on public.documents for each row execute function public.audit_row();
create trigger audit_plans     after insert or update or delete on public.plans     for each row execute function public.audit_row();
create trigger audit_actions   after insert or update or delete on public.actions   for each row execute function public.audit_row();
create trigger audit_users     after update on public.users                         for each row execute function public.audit_row();

-- ---------------------------------------------------------------------------
-- New auth user → users row + "self" person.
-- ---------------------------------------------------------------------------
create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  insert into public.users (id) values (new.id);
  insert into public.people (owner_user_id, name, relation)
  values (new.id, coalesce(new.raw_user_meta_data ->> 'name', 'Me'), 'self');
  return new;
end $$;

create trigger on_auth_user_created after insert on auth.users
  for each row execute function public.handle_new_user();
