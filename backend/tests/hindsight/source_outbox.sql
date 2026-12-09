-- Manual PostgreSQL contract test after applying the memory outbox migration.
-- All fixtures and lease changes roll back; no real source content is changed.
BEGIN;
DO $$
DECLARE owner uuid:=(SELECT id FROM auth.users ORDER BY id LIMIT 1); folder uuid:=gen_random_uuid();
 s1 uuid:=gen_random_uuid();s2 uuid:=gen_random_uuid(); job uuid; counts jsonb; claimed integer;
BEGIN
 INSERT INTO public.folders(id,user_id,name,kind) VALUES(folder,owner,'__hindsight_transaction_test__','repo');
 INSERT INTO public.agent_journal_days(user_id,folder_id,journal_date,storage_path,content_sha256)
 VALUES(owner,folder,'2026-11-29','transaction-test',repeat('a',64));
 INSERT INTO public.agent_evidence_sessions(id,user_id,folder_id,agent,native_session_id,root_session_id)
 VALUES(s1,owner,folder,'codex','transaction-one',s1),(s2,owner,folder,'codex','transaction-two',s2);
 INSERT INTO public.agent_evidence_objects(session_id,user_id,folder_id,object_id,descriptor,producer_id,stream_id,generation,kind,sha256,byte_length,committed_revision,indexed_parser_version)
 VALUES(s1,owner,folder,'same-object','{"first_record":1,"last_record":1}', 'fixture','stream',1,'segment',repeat('b',64),1,1,1),
 (s2,owner,folder,'same-object','{"first_record":1,"last_record":1}','fixture','stream',1,'segment',repeat('b',64),1,1,1);
 ASSERT (SELECT count(*) FROM public.hindsight_source_jobs WHERE folder_id=folder)=3,'source occurrence was lost';
 counts:=public.hindsight_folder_status(owner,folder);
 ASSERT (counts->>'expected_sources')::integer=3,'source inventory mismatch';
 ASSERT (counts->>'completed_sources')::integer=0,'unsubmitted sources marked complete';
 UPDATE public.hindsight_source_jobs SET lease_until=now()+interval '1 hour' WHERE folder_id<>folder OR source_kind='original';
 ASSERT (SELECT lease_until>now()+interval '90 seconds' FROM public.hindsight_source_jobs WHERE folder_id=folder AND source_kind='journal'),'journal quiet window missing';
 UPDATE public.hindsight_source_jobs SET lease_until=now()-interval '1 second' WHERE folder_id=folder AND source_kind='journal';
 SELECT id INTO job FROM public.claim_hindsight_source_job();
 ASSERT job IS NOT NULL,'claim missing';
 ASSERT (SELECT folder_id FROM public.hindsight_source_jobs WHERE id=job)=folder,'claim scope fixture failed';
 SELECT count(*) INTO claimed FROM public.claim_hindsight_source_job();
 ASSERT claimed=0,'active lease was claimed twice';
 UPDATE public.hindsight_source_jobs SET lease_until=now()-interval '1 second' WHERE id=job;
 ASSERT (SELECT id FROM public.claim_hindsight_source_job())=job,'expired lease not recovered';
 UPDATE public.hindsight_source_jobs SET lease_until=now()-interval '1 second' WHERE folder_id=folder AND source_identity=s1::text||'/same-object';
 UPDATE public.hindsight_source_jobs SET status='failed',lease_until=now()+interval '5 minutes',created_at=now()-interval '1 day'
 WHERE folder_id=folder AND source_identity=s2::text||'/same-object';
 ASSERT (SELECT source_identity FROM public.claim_hindsight_source_job())=s1::text||'/same-object','retry cooldown blocked pending originals';
 UPDATE public.hindsight_source_jobs SET status='pending',lease_until=NULL
 WHERE folder_id=folder AND source_identity=s1::text||'/same-object';
 UPDATE public.hindsight_source_jobs SET lease_until=now()-interval '1 second'
 WHERE folder_id=folder AND source_identity=s2::text||'/same-object';
 ASSERT (SELECT source_identity FROM public.claim_hindsight_source_job())=s2::text||'/same-object','newer pending work starved an eligible retry';
 UPDATE public.hindsight_source_jobs SET status='pending',lease_until=NULL
 WHERE folder_id=folder AND source_kind='original';
 ASSERT (SELECT source_identity FROM public.claim_hindsight_source_job())=s2::text||'/same-object','newer originals starved a pending backfill';
 UPDATE public.hindsight_source_jobs SET status='completed',bank_id='qa-bank',document_ids=ARRAY['qa-doc'] WHERE folder_id=folder;
 counts:=public.hindsight_folder_status(owner,folder);
 ASSERT (counts->>'completed_sources')::integer=3,'completed source accounting mismatch';
 UPDATE public.agent_evidence_objects SET indexed_parser_version=2 WHERE session_id=s1;
 counts:=public.hindsight_folder_status(owner,folder);
 ASSERT (counts->>'completed_sources')::integer=2,'old parser revision treated as current';
 ASSERT (counts->>'pending_sources')::integer=1,'new parser revision not queued';
 ASSERT (SELECT count(*) FROM public.hindsight_source_jobs WHERE folder_id=folder)=4,'parser revision lost';
 UPDATE public.agent_evidence_sessions SET deleted_at=now() WHERE id=s1;
 ASSERT EXISTS(SELECT 1 FROM public.hindsight_purge_jobs WHERE resource_key='document:qa-bank:qa-doc'),'tombstone did not queue derived purge';
 DELETE FROM public.folders WHERE id=folder;
 ASSERT NOT EXISTS(SELECT 1 FROM public.hindsight_source_jobs WHERE folder_id=folder),'deleted folder retained source jobs';
 ASSERT EXISTS(SELECT 1 FROM public.hindsight_purge_jobs WHERE resource_key='bank:qa-bank'),'folder deletion lost derived purge';
 ASSERT NOT has_function_privilege('authenticated','public.claim_hindsight_source_job()','EXECUTE'),'lease claim exposed to user';
 ASSERT NOT has_function_privilege('anon','public.enqueue_hindsight_folder(uuid,uuid)','EXECUTE'),'anonymous enqueue exposed';
END $$;

ROLLBACK;
