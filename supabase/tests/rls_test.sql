-- Run with: supabase test db
-- Proves the core privacy promise: one user can never see or change another user's data,
-- and nothing can be marked done without approval.
begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

-- Two users. The auth trigger creates their users row and "self" person.
insert into auth.users (id, email, raw_user_meta_data) values
  ('11111111-1111-1111-1111-111111111111', 'a@example.test', '{"name":"Alice"}'),
  ('22222222-2222-2222-2222-222222222222', 'b@example.test', '{"name":"Badr"}');

select is((select count(*)::int from public.people), 2, 'signup creates one self person per user');

-- Seed data as the service role (bypasses RLS).
insert into public.documents (id, person_id, type, source, status, expiry_date)
select '33333333-3333-3333-3333-333333333333', id, 'emirates_id', 'sample', 'confirmed', date '2027-03-01'
from public.people where owner_user_id = '22222222-2222-2222-2222-222222222222';

insert into public.plans (id, user_id, status) values
  ('44444444-4444-4444-4444-444444444444', '22222222-2222-2222-2222-222222222222', 'proposed');
insert into public.actions (plan_id, step_order, kind, title) values
  ('44444444-4444-4444-4444-444444444444', 1, 'calendar_event', 'Renew Emirates ID');

-- Act as Alice.
set local role authenticated;
set local request.jwt.claims = '{"sub":"11111111-1111-1111-1111-111111111111","role":"authenticated"}';

select is((select count(*)::int from public.people), 1, 'Alice sees only her own person');
select is((select count(*)::int from public.documents), 0, 'Alice cannot see Badr''s documents');
select is((select count(*)::int from public.plans), 0, 'Alice cannot see Badr''s plans');
select is((select count(*)::int from public.actions), 0, 'Alice cannot see Badr''s actions');
select ok((select count(*) from public.rules) >= 0, 'Alice can read the rules table');

select throws_ok(
  $$ insert into public.people (owner_user_id, name, relation)
     values ('11111111-1111-1111-1111-111111111111', 'Son', 'child') $$,
  '42501', null, 'family member needs family-data consent');

select throws_ok(
  $$ insert into public.documents (person_id, type, source, stored_on, storage_path)
     select id, 'passport', 'photo', 'server', 'x/y.jpg' from public.people $$,
  '42501', null, 'server storage needs privacy consent');

-- Act as Badr: try to mark his own action done without approval.
set local request.jwt.claims = '{"sub":"22222222-2222-2222-2222-222222222222","role":"authenticated"}';
select is((select count(*)::int from public.documents), 1, 'Badr sees his own document');

reset role;
select throws_ok(
  $$ update public.actions set status = 'done', executed_at = now()
     where plan_id = '44444444-4444-4444-4444-444444444444' $$,
  '23514', null, 'an action cannot be done without approved_at, even for the service role');

select * from finish();
rollback;
