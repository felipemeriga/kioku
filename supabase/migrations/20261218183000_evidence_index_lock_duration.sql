CREATE OR REPLACE FUNCTION public.publish_agent_evidence_index(
    p_session_id uuid, p_object_id text, p_events jsonb, p_state jsonb, p_parser_version integer,
    p_complete boolean DEFAULT true)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=public
SET plan_cache_mode='force_custom_plan' AS $$
DECLARE s public.agent_evidence_sessions%ROWTYPE; e jsonb; stats record; ready boolean;
BEGIN
    SELECT * INTO s FROM public.agent_evidence_sessions WHERE id=p_session_id FOR UPDATE;
    IF NOT FOUND OR s.deleted_at IS NOT NULL THEN RETURN; END IF;
    IF NOT EXISTS(SELECT 1 FROM public.agent_evidence_objects WHERE session_id=s.id
      AND object_id=p_object_id AND committed_revision IS NOT NULL) THEN
        RAISE EXCEPTION 'evidence_not_committed';
    END IF;
    FOR e IN SELECT * FROM jsonb_array_elements(p_events) LOOP
      INSERT INTO public.agent_evidence_events(session_id,user_id,folder_id,event_id,object_id,
          stream_id,generation,record_sequence,byte_offset,byte_length,event_at,role,event_type,
          native_id,turn_id,call_id,parent_id,inherited,displayable,content_preview,content_length,source_truncated,parser_version)
      VALUES(s.id,s.user_id,s.folder_id,e->>'event_id',p_object_id,e->>'stream_id',
          (e->>'generation')::integer,(e->>'record_sequence')::bigint,(e->>'byte_offset')::bigint,
          (e->>'byte_length')::bigint,(e->>'event_at')::timestamptz,e->>'role',e->>'event_type',
          e->>'native_id',e->>'turn_id',e->>'call_id',e->>'parent_id',
          COALESCE((e->>'inherited')::boolean,false),COALESCE((e->>'displayable')::boolean,true),
          e->>'content_preview',COALESCE((e->>'content_length')::bigint,0),
          COALESCE((e->>'source_truncated')::boolean,false),p_parser_version)
      ON CONFLICT(session_id,event_id) DO UPDATE SET
          content_preview=excluded.content_preview,role=excluded.role,event_type=excluded.event_type,
          displayable=excluded.displayable,inherited=excluded.inherited,
          source_truncated=excluded.source_truncated,content_length=excluded.content_length,
          parser_version=excluded.parser_version
      WHERE agent_evidence_events.parser_version<=excluded.parser_version;
    END LOOP;
    -- Only visible representations can win. Rank each native call once and
    -- avoid rewriting tool results that an earlier batch already hid.
    WITH ranked AS (
      SELECT event_id, rank() OVER (
        PARTITION BY stream_id,generation,event_type,call_id,turn_id
        ORDER BY content_length DESC,record_sequence
      ) AS preference
      FROM public.agent_evidence_events
      WHERE session_id=s.id AND event_type='tool_result' AND call_id IS NOT NULL AND displayable
    )
    UPDATE public.agent_evidence_events e SET displayable=false
      FROM ranked r WHERE e.session_id=s.id AND e.event_id=r.event_id AND r.preference>1;
    UPDATE public.agent_evidence_sessions SET index_generation=index_generation+1 WHERE id=s.id;
    IF NOT p_complete THEN RETURN; END IF;
    UPDATE public.agent_evidence_objects SET indexed_parser_version=p_parser_version,parser_state=p_state
      WHERE session_id=s.id AND object_id=p_object_id AND indexed_parser_version<=p_parser_version;
    SELECT count(*) AS total,min(event_at) AS first_at,max(event_at) AS last_at INTO stats
      FROM public.agent_evidence_events WHERE session_id=s.id AND displayable AND NOT inherited;
    SELECT NOT EXISTS(SELECT 1 FROM public.agent_evidence_objects
      WHERE session_id=s.id AND kind='segment' AND committed_revision IS NOT NULL
        AND indexed_parser_version<p_parser_version) INTO ready;
    UPDATE public.agent_evidence_sessions SET
      event_count=stats.total,first_event_at=stats.first_at,last_event_at=stats.last_at,
      parser_version=GREATEST(parser_version,p_parser_version),
      indexed_revision=CASE WHEN ready THEN manifest_revision ELSE indexed_revision END,
      index_status=CASE WHEN ready THEN 'ready' ELSE 'pending' END WHERE id=s.id;
END $$;

NOTIFY pgrst, 'reload schema';
