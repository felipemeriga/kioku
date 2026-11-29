-- Coalesce active journal updates and reserve an independent lane for originals.
CREATE OR REPLACE FUNCTION public.queue_hindsight_journal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 INSERT INTO public.hindsight_source_jobs(user_id,folder_id,source_kind,source_identity,source_sha,lease_until)
 VALUES(NEW.user_id,NEW.folder_id,'journal',NEW.journal_date::text,NEW.content_sha256,now()+interval '2 minutes')
 ON CONFLICT DO NOTHING;
 RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION public.claim_hindsight_source_job() RETURNS SETOF public.hindsight_source_jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE candidate uuid;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('kioku.hindsight.source.claim',0));
 SELECT id INTO candidate FROM public.hindsight_source_jobs j
 WHERE ((j.status='processing' AND j.lease_until<now()) OR
        (j.status IN ('pending','failed') AND coalesce(j.lease_until,'epoch'::timestamptz)<now()
         AND (SELECT count(*) FROM public.hindsight_source_jobs WHERE status='processing' AND source_kind=j.source_kind)<1))
 ORDER BY (j.status='processing') DESC, (j.source_kind='journal') DESC, j.created_at DESC
 FOR UPDATE SKIP LOCKED LIMIT 1;
 IF candidate IS NOT NULL THEN
  RETURN QUERY UPDATE public.hindsight_source_jobs SET status='processing',lease_until=now()+interval '10 minutes',
   attempts=attempts+1,updated_at=now() WHERE id=candidate RETURNING *;
 END IF;
END $$;

NOTIFY pgrst, 'reload schema';
