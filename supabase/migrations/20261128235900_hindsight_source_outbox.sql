-- Durable source locators only: credentials and transcript bodies never enter the outbox.
CREATE TABLE IF NOT EXISTS public.hindsight_source_jobs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
 folder_id uuid NOT NULL REFERENCES public.folders(id) ON DELETE CASCADE,
 source_kind text NOT NULL CHECK (source_kind IN ('journal','original')),
 source_identity text NOT NULL,
 source_sha text NOT NULL CHECK (source_sha ~ '^[0-9a-f]{64}$'),
 session_id uuid REFERENCES public.agent_evidence_sessions(id) ON DELETE CASCADE,
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','completed','failed','obsolete')),
 operation_id uuid,
 bank_id text,
 source_parser_version integer NOT NULL DEFAULT 1,
 document_ids text[] NOT NULL DEFAULT '{}',
 next_part integer NOT NULL DEFAULT 0 CHECK (next_part>=0),
 attempts integer NOT NULL DEFAULT 0,
 lease_until timestamptz,
 error_code text,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(user_id,folder_id,source_kind,source_identity,source_sha,source_parser_version)
);
CREATE INDEX IF NOT EXISTS hindsight_source_jobs_pending ON public.hindsight_source_jobs(status,lease_until,created_at);
CREATE INDEX IF NOT EXISTS hindsight_source_jobs_folder ON public.hindsight_source_jobs(user_id,folder_id,status);
ALTER TABLE public.hindsight_source_jobs ENABLE ROW LEVEL SECURITY;
CREATE POLICY "Users read own memory sync" ON public.hindsight_source_jobs FOR SELECT TO authenticated USING (auth.uid()=user_id);
REVOKE ALL ON public.hindsight_source_jobs FROM anon,authenticated;
GRANT SELECT ON public.hindsight_source_jobs TO authenticated;
GRANT ALL ON public.hindsight_source_jobs TO service_role;

CREATE OR REPLACE FUNCTION public.queue_hindsight_journal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 INSERT INTO public.hindsight_source_jobs(user_id,folder_id,source_kind,source_identity,source_sha)
 VALUES(NEW.user_id,NEW.folder_id,'journal',NEW.journal_date::text,NEW.content_sha256)
 ON CONFLICT DO NOTHING;
 RETURN NEW;
END $$;
CREATE TRIGGER queue_hindsight_journal_after_publish AFTER INSERT OR UPDATE OF content_sha256 ON public.agent_journal_days
FOR EACH ROW EXECUTE FUNCTION public.queue_hindsight_journal();

CREATE OR REPLACE FUNCTION public.queue_hindsight_original() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF NEW.kind='segment' AND NEW.committed_revision IS NOT NULL AND NEW.indexed_parser_version>=1 THEN
  INSERT INTO public.hindsight_source_jobs(user_id,folder_id,source_kind,source_identity,source_sha,session_id,source_parser_version)
  VALUES(NEW.user_id,NEW.folder_id,'original',NEW.session_id::text||'/'||NEW.object_id,NEW.sha256,NEW.session_id,NEW.indexed_parser_version)
  ON CONFLICT DO NOTHING;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER queue_hindsight_original_after_index AFTER INSERT OR UPDATE OF indexed_parser_version,committed_revision ON public.agent_evidence_objects
FOR EACH ROW EXECUTE FUNCTION public.queue_hindsight_original();

CREATE OR REPLACE FUNCTION public.claim_hindsight_source_job() RETURNS SETOF public.hindsight_source_jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE candidate uuid;
BEGIN
 SELECT id INTO candidate FROM public.hindsight_source_jobs j
 WHERE ((j.status='processing' AND j.lease_until<now()) OR
        (j.status IN ('pending','failed') AND coalesce(j.lease_until,'epoch'::timestamptz)<now()
         AND (SELECT count(*) FROM public.hindsight_source_jobs WHERE status='processing')<2))
 ORDER BY (j.status='processing') DESC, (j.source_kind='journal') DESC, j.created_at DESC
 FOR UPDATE SKIP LOCKED LIMIT 1;
 IF candidate IS NOT NULL THEN
  RETURN QUERY UPDATE public.hindsight_source_jobs SET status='processing',lease_until=now()+interval '10 minutes',
   attempts=attempts+1,updated_at=now() WHERE id=candidate RETURNING *;
 END IF;
END $$;
REVOKE ALL ON FUNCTION public.queue_hindsight_journal() FROM PUBLIC,anon,authenticated;
REVOKE ALL ON FUNCTION public.queue_hindsight_original() FROM PUBLIC,anon,authenticated;
REVOKE ALL ON FUNCTION public.claim_hindsight_source_job() FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.claim_hindsight_source_job() TO service_role;

-- Existing journal revisions are idempotent and can be ingested gradually.
INSERT INTO public.hindsight_source_jobs(user_id,folder_id,source_kind,source_identity,source_sha)
SELECT user_id,folder_id,'journal',journal_date::text,content_sha256 FROM public.agent_journal_days
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS public.hindsight_purge_jobs (
 resource_key text PRIMARY KEY,
 bank_id text NOT NULL,
 document_id text,
 requested_at timestamptz NOT NULL DEFAULT now(),
 completed_at timestamptz,
 error_code text
);
ALTER TABLE public.hindsight_purge_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.hindsight_purge_jobs FROM PUBLIC,anon,authenticated;
GRANT ALL ON public.hindsight_purge_jobs TO service_role;

CREATE OR REPLACE FUNCTION public.queue_hindsight_folder_purge() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 INSERT INTO public.hindsight_purge_jobs(resource_key,bank_id)
 SELECT DISTINCT 'bank:'||bank_id,bank_id FROM public.hindsight_source_jobs
 WHERE folder_id=OLD.id AND bank_id IS NOT NULL
 ON CONFLICT(resource_key) DO UPDATE SET completed_at=NULL,requested_at=now();
 RETURN OLD;
END $$;
CREATE TRIGGER hindsight_folder_delete BEFORE DELETE ON public.folders FOR EACH ROW
EXECUTE FUNCTION public.queue_hindsight_folder_purge();

CREATE OR REPLACE FUNCTION public.queue_hindsight_session_purge() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF TG_OP='DELETE' OR NEW.deleted_at IS NOT NULL THEN
  INSERT INTO public.hindsight_purge_jobs(resource_key,bank_id,document_id)
  SELECT DISTINCT 'document:'||bank_id||':'||d,bank_id,d FROM public.hindsight_source_jobs,
  LATERAL unnest(document_ids) d WHERE session_id=OLD.id AND bank_id IS NOT NULL
  ON CONFLICT(resource_key) DO UPDATE SET completed_at=NULL,requested_at=now();
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER hindsight_session_delete BEFORE DELETE ON public.agent_evidence_sessions
FOR EACH ROW EXECUTE FUNCTION public.queue_hindsight_session_purge();
CREATE TRIGGER hindsight_session_tombstone AFTER UPDATE OF deleted_at ON public.agent_evidence_sessions
FOR EACH ROW WHEN (OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL)
EXECUTE FUNCTION public.queue_hindsight_session_purge();
REVOKE ALL ON FUNCTION public.queue_hindsight_folder_purge() FROM PUBLIC,anon,authenticated;
REVOKE ALL ON FUNCTION public.queue_hindsight_session_purge() FROM PUBLIC,anon,authenticated;

CREATE OR REPLACE FUNCTION public.hindsight_folder_status(p_user_id uuid,p_folder_id uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 WITH sources AS (
 SELECT 'journal'::text kind,journal_date::text identity,content_sha256 sha,1 parser_version FROM public.agent_journal_days
 WHERE user_id=p_user_id AND folder_id=p_folder_id
 UNION ALL
 SELECT 'original',o.session_id::text||'/'||o.object_id,o.sha256,o.indexed_parser_version FROM public.agent_evidence_objects o
 JOIN public.agent_evidence_sessions s ON s.id=o.session_id AND s.deleted_at IS NULL
 WHERE o.user_id=p_user_id AND o.folder_id=p_folder_id AND o.kind='segment' AND o.committed_revision IS NOT NULL
 ), current_jobs AS (
 SELECT s.kind,j.status,j.updated_at FROM sources s LEFT JOIN public.hindsight_source_jobs j
 ON j.user_id=p_user_id AND j.folder_id=p_folder_id AND j.source_kind=s.kind
 AND j.source_identity=s.identity AND j.source_sha=s.sha AND j.source_parser_version=s.parser_version
 ) SELECT jsonb_build_object('expected_sources',count(*),
 'completed_sources',count(*) FILTER(WHERE status='completed'),
 'pending_sources',count(*) FILTER(WHERE status IN ('pending','processing')),
 'failed_sources',count(*) FILTER(WHERE status='failed'),
 'unqueued_sources',count(*) FILTER(WHERE status IS NULL),
 'last_synced_at',max(updated_at) FILTER(WHERE status='completed')) FROM current_jobs;
$$;
CREATE OR REPLACE FUNCTION public.enqueue_hindsight_folder(p_user_id uuid,p_folder_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM public.folders WHERE id=p_folder_id AND user_id=p_user_id AND kind='repo') THEN
 RAISE EXCEPTION 'repository_not_found'; END IF;
 INSERT INTO public.hindsight_source_jobs(user_id,folder_id,source_kind,source_identity,source_sha)
 SELECT user_id,folder_id,'journal',journal_date::text,content_sha256 FROM public.agent_journal_days
 WHERE user_id=p_user_id AND folder_id=p_folder_id ON CONFLICT DO NOTHING;
 INSERT INTO public.hindsight_source_jobs(user_id,folder_id,source_kind,source_identity,source_sha,session_id,source_parser_version)
 SELECT o.user_id,o.folder_id,'original',o.session_id::text||'/'||o.object_id,o.sha256,o.session_id,o.indexed_parser_version
 FROM public.agent_evidence_objects o JOIN public.agent_evidence_sessions s ON s.id=o.session_id AND s.deleted_at IS NULL
 WHERE o.user_id=p_user_id AND o.folder_id=p_folder_id AND o.kind='segment' AND o.committed_revision IS NOT NULL
 AND o.indexed_parser_version>=1 ON CONFLICT DO NOTHING;
 UPDATE public.hindsight_source_jobs SET status='pending',lease_until=NULL,updated_at=now()
 WHERE user_id=p_user_id AND folder_id=p_folder_id AND status='failed';
END $$;
REVOKE ALL ON FUNCTION public.hindsight_folder_status(uuid,uuid) FROM PUBLIC,anon,authenticated;
REVOKE ALL ON FUNCTION public.enqueue_hindsight_folder(uuid,uuid) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.hindsight_folder_status(uuid,uuid) TO service_role;
GRANT EXECUTE ON FUNCTION public.enqueue_hindsight_folder(uuid,uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.hindsight_indexed_folders(p_user_id uuid,p_folder_ids uuid[]) RETURNS TABLE(folder_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT DISTINCT j.folder_id FROM public.hindsight_source_jobs j
 WHERE j.user_id=p_user_id AND j.folder_id=ANY(p_folder_ids) AND j.bank_id IS NOT NULL
 AND j.status IN ('processing','completed');
$$;
REVOKE ALL ON FUNCTION public.hindsight_indexed_folders(uuid,uuid[]) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.hindsight_indexed_folders(uuid,uuid[]) TO service_role;

NOTIFY pgrst, 'reload schema';
