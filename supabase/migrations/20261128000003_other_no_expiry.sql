-- D-052: a document of an unknown type ("other": a library or gym card) may truly have no
-- expiry date. The user says so on the confirm screen; it is then saved with none and stays
-- out of the plan and the reminders. Every type with renewal rules still needs an expiry.
alter table public.documents drop constraint confirmed_needs_expiry;
alter table public.documents add constraint confirmed_needs_expiry
  check (status <> 'confirmed' or expiry_date is not null or type = 'other');
