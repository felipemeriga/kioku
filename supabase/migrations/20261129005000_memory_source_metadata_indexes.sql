-- Cover the canonical source eligibility and metadata checks without fetching
-- preview bodies for every matched archive chunk. Previews are read for the page.
-- On a live database these indexes can be built CONCURRENTLY before applying
-- this transactional migration; IF NOT EXISTS preserves those completed builds.
CREATE INDEX IF NOT EXISTS agent_evidence_memory_source_metadata
 ON public.agent_evidence_events(session_id,event_id)
 INCLUDE(user_id,event_at,role,event_type,record_sequence,call_id,source_truncated)
 WHERE displayable AND NOT inherited;
CREATE INDEX IF NOT EXISTS agent_evidence_memory_published_objects
 ON public.agent_evidence_objects(session_id,object_id)
 WHERE memory_index_version>=1 AND committed_revision IS NOT NULL;
