-- Fast index for the PYQ search path (match_pyq, pyq.embedding vector(1536)).
--
-- Why: pyq.embedding has no index, so every "Previous Year Questions" search (on click, and on
-- every /reply-availability check) does a full sequential scan + sort over all 11,422 pyq rows.
-- Measured live against the real project (three repeats of the same RPC call, each a fresh
-- query): 7.9s, 5.0s, 2.3s -- a plain indexed GET against the same table and connection pool
-- took ~0.1s every time. That multi-second RPC is the single biggest piece of the "Previous
-- Year Questions button appears late" latency (see search_pyq's "raw_rpc" timing in
-- reply_availability's own diagnostic log, REPLY_AVAILABILITY_TIMING_LOG=true) -- large enough
-- that even starting the search as early as possible (chat.html's chapterHeaderClosed prefetch)
-- can't fully hide it behind a short answer's remaining stream time.
--
-- match_pyq's own SQL is NOT changed by this file -- only an index is added, so this cannot
-- change which rows match_pyq returns or their order (an HNSW scan backing the exact same
-- `order by embedding <=> query_embedding limit match_count` the function already runs).
--
-- No DDL access from this repo -- run in the Supabase SQL editor, one step at a time. 1536 dims
-- is within pgvector's native HNSW limit (2,000), so no halfvec cast is needed (unlike the
-- Hindi NCERT 3,072-dim case in add_ncert_hi_gemini_hnsw_index.sql).

-- STEP 1. Build the index (expect roughly tens of MB for 11,422 rows at 1536 dims -- check
--         Dashboard -> Database size stays comfortably under the Free 500 MB). Not CONCURRENTLY:
--         the SQL editor runs in a transaction, and nothing writes this table at runtime. If the
--         editor itself times out, the build keeps running server-side -- check with
--         `select * from pg_stat_progress_create_index;` and wait for STEP 2 to show the index.
--         No parallel workers / modest maintenance_work_mem: a parallel HNSW build puts
--         maintenance_work_mem in a shared memory segment, which failed with "could not resize
--         shared memory segment" on Supabase Free for the Hindi NCERT index at 128MB -- same
--         precaution here.
set statement_timeout = '15min';
set max_parallel_maintenance_workers = 0;
set maintenance_work_mem = '64MB';
create index if not exists pyq_embedding_hnsw
  on public.pyq
  using hnsw (embedding vector_cosine_ops)
  where embedding is not null;

-- STEP 2. Confirm it exists.
select indexname, pg_size_pretty(pg_relation_size(indexname::regclass)) as size
from pg_indexes where indexname = 'pyq_embedding_hnsw';

-- STEP 3. Check the planner actually uses it (plan should show "Index Scan using
--         pyq_embedding_hnsw", not "Seq Scan").
explain
select id from pyq
where embedding is not null
order by embedding <=> (select embedding from pyq where embedding is not null limit 1)
limit 10;

-- ROLLBACK (instant, no data change -- match_pyq's own SQL never referenced the index by name):
-- drop index if exists pyq_embedding_hnsw;
