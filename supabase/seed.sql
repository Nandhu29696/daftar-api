-- Dependency rules for the launch document types.
-- Evidence for every value: docs/research/rules-evidence.md (D-024, checked 25 Nov 2026).
-- ALL ROWS ARE UNVERIFIED (verified = false → shown as [Simulated]): only secondary sources were
-- found. To verify a row, set source_url to the exact official page, verified = true and
-- verified_at = now(). The table refuses verified = true without a source_url.

insert into public.rules (emirate, doc_type, depends_on, renew_window_days, min_validity_days, grace_days, notes, source_url, verified)
values
  ('ALL', 'passport', '{}', 180, 180, 0,
   'Visa renewal needs about 6 months of passport validity, so renewal starts 180 days ahead.',
   'https://icp.gov.ae', false),

  ('ALL', 'health_insurance', '{}', 30, 0, 0,
   'Valid health insurance is mandatory before a residence visa renewal; a lapsed policy must be replaced first.',
   'https://www.dha.gov.ae', false),

  ('ALL', 'residence_visa', '{passport,health_insurance}', 30, 0, 30,
   'Sources quote 30, 60 or 180 days for the renewal window; 30 is used so Daftar never says to apply too early. '
   'Medical fitness test (18+) goes in the checklist. Grace period after expiry varies by visa category.',
   'https://icp.gov.ae', false),

  ('ALL', 'emirates_id', '{residence_visa}', 30, 0, 30,
   'Renewed together with the residence visa; a renewal without it may be rejected.',
   'https://icp.gov.ae', false),

  ('DXB', 'tenancy_contract', '{emirates_id}', 90, 0, 0,
   'Ejari registration needs the tenant''s valid Emirates ID. 90-day notice before the end date is widely quoted.',
   'https://dubailand.gov.ae', false)
on conflict (emirate, doc_type) do nothing;
