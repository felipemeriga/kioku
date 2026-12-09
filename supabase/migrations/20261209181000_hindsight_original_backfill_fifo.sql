-- Drain originals in arrival order, including historical backfills.
CREATE OR REPLACE FUNCTION public.claim_hindsight_source_job() RETURNS SETOF public.hindsight_source_jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE candidate uuid;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('kioku.hindsight.source.claim',0));
 SELECT id INTO candidate FROM public.hindsight_source_jobs j
 WHERE ((j.status='processing' AND j.lease_until<now()) OR
        (j.status IN ('pending','failed') AND coalesce(j.lease_until,'epoch'::timestamptz)<now()
         AND (SELECT count(*) FROM public.hindsight_source_jobs WHERE status='processing' AND source_kind=j.source_kind)<1))
 ORDER BY (j.status='processing') DESC, (j.source_kind='journal') DESC,
          CASE WHEN j.source_kind='original' THEN (j.status='failed') END DESC,
          CASE WHEN j.source_kind='original' AND j.status='failed' THEN j.lease_until END ASC,
          CASE WHEN j.source_kind='original' AND j.status='pending' THEN j.created_at END ASC,
          j.created_at DESC, j.id
 FOR UPDATE SKIP LOCKED LIMIT 1;
 IF candidate IS NOT NULL THEN
  RETURN QUERY UPDATE public.hindsight_source_jobs SET status='processing',lease_until=now()+interval '10 minutes',
   attempts=attempts+1,updated_at=now() WHERE id=candidate RETURNING *;
 END IF;
END $$;

NOTIFY pgrst, 'reload schema';
