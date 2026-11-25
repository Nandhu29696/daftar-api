-- Daftar: private bucket for document images (D-015).
-- Only used when the user consents to server processing; by default documents stay on the phone.
-- Path convention: documents/<auth user id>/<document id>.<ext>
-- Each user can read, add and delete only files under their own folder. No public URLs.
--
-- Wrapped in a check so the migration also applies to a database started without the storage
-- service (e.g. `supabase db start` in local tests).

do $$
begin
  if to_regclass('storage.buckets') is null then
    raise notice 'storage schema not present; skipping documents bucket';
    return;
  end if;

  insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
  values ('documents', 'documents', false, 10485760,  -- 10 MB
          array['image/jpeg', 'image/png', 'image/heic', 'image/webp', 'application/pdf'])
  on conflict (id) do update
    set public = false,
        file_size_limit = excluded.file_size_limit,
        allowed_mime_types = excluded.allowed_mime_types;

  execute $p$
    create policy documents_read_own on storage.objects for select to authenticated
    using (bucket_id = 'documents' and (storage.foldername(name))[1] = (select auth.uid())::text)
  $p$;

  -- Upload only with server-processing consent (Agent Card approval point).
  execute $p$
    create policy documents_insert_own on storage.objects for insert to authenticated
    with check (
      bucket_id = 'documents'
      and (storage.foldername(name))[1] = (select auth.uid())::text
      and exists (select 1 from public.users u
                  where u.id = (select auth.uid()) and u.consent_server_processing)
    )
  $p$;

  execute $p$
    create policy documents_delete_own on storage.objects for delete to authenticated
    using (bucket_id = 'documents' and (storage.foldername(name))[1] = (select auth.uid())::text)
  $p$;
end $$;
