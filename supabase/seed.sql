-- Dependency rules for the launch document types.
-- Evidence: docs/research/rules-evidence.md (D-024, official pages checked 25 Nov 2026).
--
-- `verified = true` means the DEPENDENCY in the row (what must be valid first, and for how long)
-- is stated on the official page in source_url. The renewal windows are Daftar's planning
-- choices; where no official page states one, the notes say so.

insert into public.rules (emirate, doc_type, depends_on, renew_window_days, min_validity_days, grace_days, notes, source_url, verified, verified_at)
values
  ('ALL', 'passport', '{}', 180, 180, 0,
   'ICP: residence renewal requires a "Passport valid for no less than 6 months". Renewal starts 180 days ahead so the visa is never blocked.',
   'https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e66', true, '2026-11-25'),

  ('ALL', 'health_insurance', '{}', 30, 0, 0,
   'ICP lists "Valid health insurance" for every residence renewal category. The 30-day window is Daftar''s choice.',
   'https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e66', true, '2026-11-25'),

  ('ALL', 'residence_visa', '{passport,health_insurance}', 30, 0, 30,
   'ICP: needs a passport valid 6+ months and valid health insurance; medical report for most categories. '
   'Grace period 30 days for most categories (60, 90 or 180 for some). '
   'No official page states how early renewal may start: 30 days is Daftar''s conservative choice. '
   'Dubai (GDRFA) sub-service pages not yet checked.',
   'https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e66', true, '2026-11-25'),

  ('ALL', 'emirates_id', '{residence_visa}', 30, 0, 30,
   'ICP: the ID renewal is submitted with the residence application (all emirates except Dubai, where GDRFA handles residence). '
   'ICP allows ID renewal once under 6 months remain; Daftar plans it with the visa.',
   'https://icp.gov.ae/en/services-details?serviceid=64afe3c1035448005bd52e5d', true, '2026-11-25'),

  ('DXB', 'tenancy_contract', '{emirates_id}', 90, 0, 0,
   'DLD Ejari (service centres): "Presentation of the Emirates ID of the applicant". '
   'The 90-day notice period is not stated on the pages checked: Daftar''s choice until confirmed.',
   'https://dubailand.gov.ae/en/eservices/register-renew-tenancy-contract/', true, '2026-11-25')
on conflict (emirate, doc_type) do nothing;
