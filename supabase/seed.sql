-- Dependency rules for the four launch document types.
-- ALL ROWS ARE UNVERIFIED (verified = false → shown as [Simulated]) until checked against the
-- official source for each emirate. Tracker item D-024. Do not flip `verified` without a source_url
-- pointing at the exact page that states the rule.

insert into public.rules (emirate, doc_type, depends_on, renew_window_days, min_validity_days, grace_days, notes, source_url, verified)
values
  ('ALL', 'passport', '{}', 180, 180, 0,
   'Renew well ahead: visa renewal needs a passport with about 6 months of remaining validity.',
   null, false),

  ('ALL', 'health_insurance', '{}', 30, 0, 0,
   'Valid health insurance is needed before the residence visa can be renewed (mandatory in DXB and AUH).',
   null, false),

  ('ALL', 'residence_visa', '{passport,health_insurance}', 30, 0, 30,
   'Passport and health insurance must be valid first. Fines may apply after the grace period.',
   'https://icp.gov.ae', false),

  ('ALL', 'emirates_id', '{residence_visa}', 30, 0, 30,
   'Emirates ID follows the residence visa; renewing the visa usually renews the ID with it.',
   'https://icp.gov.ae', false),

  ('DXB', 'tenancy_contract', '{emirates_id}', 90, 0, 0,
   'Ejari registration needs a valid Emirates ID. Landlord notice periods often apply 90 days before end.',
   'https://dubailand.gov.ae', false)
on conflict (emirate, doc_type) do nothing;
