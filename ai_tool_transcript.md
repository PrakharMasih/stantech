# Understand the codebase

> understand the code completely from start to end

<details><summary>2 previous messages</summary>

> I’ll read the project from `app.py` outward, then trace its startup, request handling, and data flow.
>
> I’ve mapped all ten CRM endpoints and compared the SQLAlchemy models with the checked-in database. I’ll now exercise the main request flows against a fresh temporary database. Running `python app.py` in the project would reset `crm.db`.
</details>

I read all of `app.py`, checked the SQLite schema, and exercised all ten CRM endpoints against a temporary seeded database. It’s a single-file, multi-tenant CRM API for human sales reps and an AI sales agent. The API stores leads and notes, tracks lead ownership, exposes due follow-ups for agents to poll, and queues outbound messages. The agent and WhatsApp delivery worker sit outside this project. [Project README](./README.md:7)

## Startup, storage, and request flow

- **Startup.** Running `python app.py` drops and recreates the tables in `crm.db`, seeds two tenants, six users, 60 leads, notes, and three follow-ups, then starts Uvicorn on port 8000. Importing `app` registers the routes without running the seed. [Startup code](./app.py:329)
- **Storage.** SQLAlchemy maps six tables. Tenants define time zones. Users belong to tenants and can be marked as agents. Leads belong to tenants and can have an owner. Notes link to a lead and an author. Follow-ups and outbound messages each store a tenant ID and a lead ID. [Database models](./app.py:26)
- **Request flow.** FastAPI validates headers, path and query parameters, and JSON bodies. `get_db()` provides a SQLAlchemy session and closes it after the request. Each CRM route reads `X-Tenant-Id`. Claiming a lead, writing a note, and queuing a message also read `X-User-Id` and check that the user belongs to the declared tenant. That check verifies membership based on caller-supplied headers. Writes commit and refresh the row before returning a Pydantic response. [Dependencies and schemas](./app.py:97)

## What each endpoint does

| Endpoint | Behavior |
|---|---|
| `POST /leads` | Creates an unowned lead in the `new` stage. |
| `GET /leads` | Lists tenant leads by descending ID. Supports pagination and case-insensitive substring search by name or company. |
| `GET /leads/{lead_id}` | Returns one lead for the tenant, including the owner’s name when assigned. Returns `404` if the lookup finds no match. |
| `POST /leads/{lead_id}/claim` | Assigns an unowned lead to the acting user and moves it from `new` to `contacted`. Returns `409` if it already has an owner. |
| `GET /leads/{lead_id}/notes` | Returns notes newest first, including each author’s name. The query filters by lead ID alone. |
| `POST /leads/{lead_id}/notes` | On an unowned lead, any recognized user in the tenant can write a note. On an owned lead, the owner or the tenant’s agent can write. |
| `POST /leads/{lead_id}/followups` | Stores a follow-up and returns its UTC field and a formatted tenant-local time. |
| `GET /followups/due` | Returns unfinished follow-ups due by the cutoff, earliest first. The default cutoff is 60 minutes from now, and overdue rows are included. |
| `POST /messages` | Inserts a `queued` message. The channel defaults to `whatsapp`, and an optional `Idempotency-Key` is stored with the row. |
| `GET /messages` | Lists tenant message records by ascending ID, optionally for one lead. The response includes the channel and status. |

## Where the behavior breaks

| Finding | Cause and effect |
|---|---|
| **#4127 · Follow-up time** | The handler strips time-zone information and stores the submitted clock time as UTC. I verified that scheduling `09:00` for Acme returns `14:30 IST`. [Follow-up creation](./app.py:265) |
| **#4131 · Apostrophes in search** | The search term is interpolated directly into SQL. A name containing an apostrophe can break the SQL string, and the interpolation creates a SQL injection risk. [Lead search](./app.py:197) |
| **#4140 · Pagination overlap** | The unfiltered branch fetches `page_size + 1` rows and returns all of them. I verified that two adjacent pages requested at size 10 each returned 11 rows and shared one lead. [Pagination](./app.py:209) |
| **Tenant isolation on note reads** | The notes endpoint receives a tenant header, but the query never uses it to establish that the lead belongs to that tenant. This creates a cross-tenant disclosure risk. [Note retrieval](./app.py:241) |
| **Duplicate messages on retry** | The key is stored as ordinary data. There’s no lookup or uniqueness constraint to enforce it. I verified that sending the same request twice with the same key creates two queue records. [Message queueing](./app.py:295) |
| **Concurrent lead claims** | Ownership is checked in a read and assigned in a later write. Two workers can both see an unowned lead before either saves, so both can believe they claimed it. I identified this race from the code. [Lead claim](./app.py:223) |

> \#4127 - Follow-ups fire at the wrong time.\
> A rep at Acme scheduled a follow-up for 9:00 AM. The agent called the customer\
> at 2:30 PM. Every follow-up is off by the same amount.\
> resolve this and check all edgecases validate it through writing valid testcases

<details><summary>3 previous messages</summary>

> I’ll fix the local-to-UTC conversion, then add API tests for the Acme report, due-time boundaries, and daylight-saving transitions.
>
> The scheduling code currently stores the submitted wall-clock value as UTC. I’ll test the fix against both half-hour and quarter-hour offsets. For daylight-saving transitions, I’ll make ambiguous local times require an explicit offset and return a validation error for local times that never occur.
>
> <details><summary>Created a file, edited a file</summary>
>
> - Wrote `./test_followups.py` (+208 -0)
> - Wrote `./app.py` (+42 -7)
>
> </details>
</details>

Fixed #4127. A follow-up scheduled for **9:00 AM in Acme’s time zone** is now stored as **03:30 UTC**, displays as **9:00 AM IST**, and becomes eligible for polling at the correct time. [app.py](./app.py:290)

The regression test reproduced the original bug before the fix. **All 11 API tests now pass**, covering fractional offsets, date rollovers, daylight-saving gaps and repeated hours, invalid inputs, and polling boundaries. Ambiguous local times require an explicit UTC offset. [test_followups.py](./test_followups.py:94)

Run the suite with `.venv/bin/python -m unittest discover -v`. Previously mis-scheduled records require the original requested local times to correct safely.

> | **#4131 · Apostrophes in search** | The search term is interpolated directly into SQL. A name containing an apostrophe can break the SQL string, and the interpolation creates a SQL injection risk. [Lead search (line 197)](./app.py:197) |
> | --------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
>
> resolve this bug , test it accross different scenerios and write valid testcases to test the code properly

<details><summary>3 previous messages</summary>

> I’ll parameterize the lead search and add API tests for apostrophes, case-insensitive matching, tenant scoping, and pagination within search results.
>
> <details><summary>Created 2 files, edited 2 files</summary>
>
> - Wrote `./app.py` (+11 -4)
> - Wrote `./api_test_support.py` (+58 -0)
> - Wrote `./test_followups.py` (+4 -53)
> - Wrote `./test_lead_search.py` (+73 -0)
>
> </details>
>
> All 18 tests pass, including seven new search tests. I’ll make one final read-only check against the supplied database using the two names from the ticket.
</details>

Fixed **#4131**. Lead search now passes the search term to SQLite as a bound parameter, so apostrophes are handled as part of the name. I verified against the supplied database that searches for `O'Brien` and `D'Souza` both return HTTP 200 and the expected leads. [app.py](./app.py:222)

Added **7 API tests** covering straight and curly apostrophes, company names with punctuation, case-insensitive matching, tenant isolation, empty and no-match searches, and pagination. The tests also verify the existing `%` and `_` wildcard behavior. [test_lead_search.py](./test_lead_search.py:29)

**All 18 tests pass.** Run them with `.venv/bin/python -m unittest discover -v`.

> | **#4140 · Pagination overlap** | The unfiltered branch fetches `page_size + 1` rows and returns all of them. I verified that two adjacent pages requested at size 10 each returned 11 rows and shared one lead. [Pagination (line 209)](./app.py:209) |
> | ------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
>
> resolve pagination issue bug , fix invalid page size and validate it with edgecase testing

<details><summary>4 previous messages</summary>

> I’ll fix the overlapping pages and test page boundaries and invalid inputs for both filtered and unfiltered lead lists.
>
> <details><summary>Created a file</summary>
>
> - Wrote `./test_lead_pagination.py` (+74 -0)
>
> </details>
>
> The regression tests confirmed two issues. The unfiltered list returns an extra row, and FastAPI currently accepts values like `10.0` and `1_0` as page sizes. I’ll keep the existing 1–100 range and require integer notation.
>
> <details><summary>Edited 2 files</summary>
>
> - Wrote `./app.py` (+23 -5)
> - Wrote `./app.py` (+2 -2)
> - Wrote `./test_lead_pagination.py` (+11 -0)
> - Wrote `./app.py` (+2 -5)
>
> </details>
</details>

Fixed **#4140**. `GET /leads` now returns at most `page_size` leads. I verified that paging through Acme’s 42 seeded leads with `page_size=10` returned **10, 10, 10, 10, and 2** leads, each exactly once. [app.py](./app.py:229)

`page_size` accepts integers from **1 to 100** and defaults to **20**. Invalid page numbers and sizes return **HTTP 422**. Valid pages beyond the available results return an empty list.

**All 27 tests pass**, including 9 new tests covering filtered and unfiltered pagination, size limits, malformed inputs, partial pages, and very large offsets. [test_lead_pagination.py](./test_lead_pagination.py:30)

> | **Tenant isolation on note reads** | The notes endpoint receives a tenant header, but the query never uses it to establish that the lead belongs to that tenant. This creates a cross-tenant disclosure risk. [Note retrieval (line 241)](./app.py:241) |
> | ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
>
> check the root cause of the issue first then resolve tenant isolation issue as it is high stake issue , validate with valid test cases , cover all the edgecases

<details><summary>6 previous messages</summary>

> I’ll trace how note reads authorize access to a lead, then fix the tenant check and test the permitted and denied cases.
>
> <details><summary>Explored 2 files, ran 2 commands</summary>
>
> <details><summary>Explored 2 files</summary>
>
> - Read `./app.py`
> - Read `./README.md`
>
> </details>
>
> - Ran `sqlite3 -readonly crm.db 'SELECT count(*) AS notes_with_missing_or_cross_tenant_links FROM notes AS n LEFT JOIN leads AS l ON l.id = n.lead_id LEFT JOIN users AS u ON u.id = n.author_id WHERE l.id IS NULL OR u.id IS NULL OR l.tenant_id <> u.tenant_id;'`
>
> - Ran `rg -n 'list_notes|add_note|Note\b|current_user|lead not found|dependency_overrides' app.py test_*.py api_test_support.py`
>
> </details>
>
> The source confirms the cause. The route parses `X-Tenant-Id`, then fetches notes by lead ID alone. I’ll scope the read to the lead’s tenant so a foreign lead and a missing lead get the same `404`, while an in-tenant lead with no notes still returns `[]`.
>
> <details><summary>Created a file, edited 2 files, explored a search, ran 2 commands</summary>
>
> - Wrote `./app.py` (+12 -3)
>
> - Wrote `./api_test_support.py` (+6 -2)
> - Wrote `./test_note_isolation.py` (+109 -0)
>
> <details><summary>Explored a search</summary>
>
> - Searched for `^def (tenant_id|list_notes|add_note)|^class NoteIsolationTests|^    async def test_` in `app.py`
>
> </details>
>
> - Ran `shasum -a 256 crm.db README.md requirements.txt`
>
> - Ran `.venv/bin/python -B -m unittest discover -v`
>
> </details>
>
> All 35 tests pass, including checks that both tenants can read their own notes and that foreign and missing leads return the same response. I’ll make a final read-only check against the supplied database to confirm the fix still returns every valid seeded note.
>
> <details><summary>Ran a command</summary>
>
> - Ran `.venv/bin/python -B - <<'PY'
> import asyncio
> from pathlib import Path
>
> from sqlalchemy import create_engine
> from sqlalchemy.orm import Session
>
> import app as crm
> from api_test_support import ApiTestCase
>
>
> async def check_seeded_notes():
>     db_file = Path("crm.db").resolve().as_uri()
>     engine = create_engine(f"sqlite:///{db_file}?mode=ro&uri=true")
>
>     def get_read_only_db():
>         with Session(engine) as db:
>             yield db
>
>     crm.app.dependency_overrides[crm.get_db] = get_read_only_db
>     client = ApiTestCase()
>     try:
>         with Session(engine) as db:
>             leads = db.query(crm.Lead.id, crm.Lead.tenant_id).all()
>             expected = {(lead_id, tenant): {row.id for row in db.query(crm.Note.id).filter_by(lead_id=lead_id)}
>                         for lead_id, tenant in leads}
>
>         total = 0
>         for (lead_id, tenant), expected_ids in expected.items():
>             status, notes = await client.request("GET", f"/leads/{lead_id}/notes", tenant)
>             assert status == 200 and {note["id"] for note in notes} == expected_ids
>             assert all(note["lead_id"] == lead_id for note in notes)
>             total += len(notes)
>
>         print(f"Verified authorized retrieval of all {total} seeded notes across {len(leads)} lead lists.")
>     finally:
>         crm.app.dependency_overrides.pop(crm.get_db)
>         engine.dispose()
>
>
> asyncio.run(check_seeded_notes())
> PY`
>
> </details>
</details>

**Root cause:** `GET /leads/{lead_id}/notes` accepted `X-Tenant-Id` but fetched notes by lead ID alone. The query never checked whether the lead belonged to the requesting tenant.

**Fixed:** A tenant-scoped query now enforces that relationship and excludes notes with missing or cross-tenant authors. Foreign and missing leads return the same `404`. A lead in the requesting tenant with no notes returns `200` and `[]`. [app.py](./app.py:287)

**Verified:** All 35 tests pass, including 8 new tests covering both tenants, invalid headers, orphaned records, and existing note-write permissions. I also verified that all 53 seeded notes remain readable by their owning tenants. [test_note_isolation.py](./test_note_isolation.py:36)

Production isolation depends on a trusted authentication layer setting or verifying `X-Tenant-Id`.

> | **Concurrent lead claims** | Ownership is checked in a read and assigned in a later write. Two workers can both see an unowned lead before either saves, so both can believe they claimed it. I identified this race from the code. [Lead claim (line 223)](./app.py:223) |
> | -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
>
> check the rootcause of this issue then resolve it with valid edgecse testing

<details><summary>6 previous messages</summary>

> I’ll trace the claim transaction, then test that concurrent requests produce one winner and a consistent stored owner.
>
> <details><summary>Explored 2 files, ran 3 commands</summary>
>
> <details><summary>Explored a file</summary>
>
> - Read `./app.py`
>
> </details>
>
> - Ran `sqlite3 -readonly crm.db 'SELECT sqlite_version(); PRAGMA journal_mode;'`
>
> <details><summary>Explored a file</summary>
>
> - Read `./api_test_support.py`
>
> </details>
>
> - Ran `rg -n 'claim|already owned|concurren|workers|retry' README.md app.py test_*.py`
>
> - Ran `.venv/bin/python -B -c 'import sqlite3, sqlalchemy; print(sqlite3.sqlite_version, sqlalchemy.__version__)'`
>
> </details>
>
> The claim handler reads the owner and writes it in separate steps, so two requests can both pass the ownership check. I’ll put the ownership check and stage change in one conditional SQLite update, then test with two requests reaching that update together.
>
> <details><summary>Created a file, edited 3 files, explored a search, ran 2 commands</summary>
>
> - Wrote `./app.py` (+14 -9)
>
> - Wrote `./api_test_support.py` (+4 -4)
> - Wrote `./test_lead_claims.py` (+110 -0)
>
> <details><summary>Explored a search</summary>
>
> - Searched for `^def claim_lead|^class LeadClaimTests|concurrent_claim|validate_` in `app.py`
>
> </details>
>
> - Ran `shasum -a 256 crm.db`
>
> - Ran `.venv/bin/python -B -m unittest discover -v`
>
> - Wrote `./app.py` (+3 -2)
> - Wrote `./test_lead_claims.py` (+1 -1)
>
> </details>
>
> The synchronized tests produce one `200` and one `409` for the same lead, and both requests succeed when they target different leads. I’ll repeat those cases to check that the results hold across runs.
>
> <details><summary>Ran 3 commands</summary>
>
> - Ran `shasum -a 256 crm.db`
> - Ran `.venv/bin/python -B - <<'PY'
> import unittest
> from test_lead_claims import LeadClaimTests
>
> races = [
>     'test_concurrent_claims_by_different_users_have_one_winner',
>     'test_concurrent_retries_by_the_same_user_claim_once',
>     'test_concurrent_claims_on_different_leads_both_succeed',
> ]
> suite = unittest.TestSuite(LeadClaimTests(name) for _ in range(20) for name in races)
> result = unittest.TextTestRunner().run(suite)
> raise SystemExit(not result.wasSuccessful())
> PY`
> - Ran `.venv/bin/python -B -m unittest discover`
>
> </details>
</details>

Fixed the concurrent lead claim race. The old handler checked ownership before writing it, so two workers could both see an unowned lead and overwrite each other’s claims.

SQLite now checks that the lead is still unowned in the same update that assigns the owner and moves a `new` lead to `contacted`. When two requests claim the same lead, one receives `200` and the other receives `409`. The stored owner matches the winning response. [app.py](./app.py:269)

**All 43 tests pass**, including 8 new tests for concurrent claims, same-user retries, independent leads, stage preservation, and tenant access. The three concurrency tests also passed 60 repeated runs in total. [test_lead_claims.py](./test_lead_claims.py:72)

> | **Duplicate messages on retry** | The key is stored as ordinary data. There’s no lookup or uniqueness constraint to enforce it. I verified that sending the same request twice with the same key creates two queue records. [Message queueing (line 295)](./app.py:295) |
> | ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
>
> Get the rootcause of this issue

<details><summary>2 previous messages</summary>

> I’ll check how `POST /messages` uses the idempotency key and what SQLite enforces when a request is retried.
>
> <details><summary>Explored a file, ran 2 commands</summary>
>
> <details><summary>Explored a file</summary>
>
> - Read `./app.py`
>
> </details>
>
> - Ran `sqlite3 -readonly crm.db '.schema outbound_messages'`
>
> - Ran `rg -n 'class OutboundMessage|class MessageOut|def send_message|def list_messages|idempotency_key|retries any call' app.py README.md test_*.py`
>
> </details>
</details>

The root cause is **missing idempotency at the queue write**. `POST /messages` copies the `Idempotency-Key` into a new row and commits it on every valid request. The handler never checks for an existing message with that key, and SQLite allows multiple rows with the same key. [Message handler](./app.py:367) · [Database model](./app.py:86)

If the first request commits but the response times out, the agent retries. That retry creates a second `queued` row with a different message ID, even when the key and payload are identical. A delivery worker can then process both rows as separate messages. [Retry behavior](./README.md:31)

> resolve **Duplicate messages on retry** and validate it with valid testcases

<details><summary>6 previous messages</summary>

> I’ll make message enqueueing idempotent for requests with a key, then test retries, concurrent requests, and reuse of a key with a different payload.
>
> <details><summary>Explored 2 files, a list, ran 2 commands</summary>
>
> <details><summary>Explored 2 files</summary>
>
> - Read `./app.py`
> - Read `./api_test_support.py`
>
> </details>
>
> - Ran `rg -n 'seed\(|uvicorn|create_all|migration|idempotency|outbound_messages' app.py README.md test_*.py api_test_support.py`
>
> - Ran `sqlite3 -readonly crm.db 'PRAGMA index_list(outbound_messages); SELECT count(*) FROM outbound_messages; SELECT count(*) FROM (SELECT tenant_id, idempotency_key FROM outbound_messages WHERE idempotency_key IS NOT NULL GROUP BY tenant_id, idempotency_key HAVING count(*) > 1);'`
>
> <details><summary>Explored a list</summary>
>
> - Listed files
>
> </details>
>
> </details>
>
> I’ll scope each key to its tenant. A matching retry will return the original message ID, and reuse with a different lead, channel, or body will return `409`. I’ll put the lookup and insert in one SQLite statement so concurrent retries can’t both enqueue.
>
> <details><summary>Created a file, edited 3 files, explored a search, ran 2 commands</summary>
>
> - Wrote `./app.py` (+28 -8)
>
> - Wrote `./api_test_support.py` (+19 -2)
> - Wrote `./test_lead_claims.py` (+1 -15)
> - Wrote `./test_message_idempotency.py` (+120 -0)
>
> <details><summary>Explored a search</summary>
>
> - Searched for `^def send_message|SQLite serializes|^class MessageIdempotencyTests|^    async def test_` in `app.py`
>
> </details>
>
> - Ran `shasum -a 256 crm.db README.md requirements.txt`
>
> - Ran `.venv/bin/python -B -m unittest discover -v`
>
> </details>
>
> All 53 tests pass so far, including the two concurrent retry cases. I’ll repeat those races and verify the fix against a temporary copy of the supplied database to confirm it works with the existing schema.
>
> <details><summary>Ran 3 commands</summary>
>
> - Ran `shasum -a 256 crm.db`
> - Ran `.venv/bin/python -B - <<'PY'
> import unittest
> from test_message_idempotency import MessageIdempotencyTests
>
> races = [
>     'test_concurrent_matching_requests_share_one_message',
>     'test_concurrent_different_payloads_with_same_key_have_one_winner',
> ]
> suite = unittest.TestSuite(MessageIdempotencyTests(name) for _ in range(20) for name in races)
> result = unittest.TextTestRunner().run(suite)
> raise SystemExit(not result.wasSuccessful())
> PY`
> - Ran `.venv/bin/python -B - <<'PY'
> import asyncio
> from pathlib import Path
> from shutil import copyfile
> from tempfile import TemporaryDirectory
>
> from sqlalchemy import create_engine
> from sqlalchemy.orm import Session
>
> import app as crm
> from api_test_support import ApiTestCase
>
>
> async def check_existing_schema(database):
>     engine = create_engine(f'sqlite:///{database}', connect_args={'check_same_thread': False})
>
>     def get_existing_db():
>         with Session(engine) as db:
>             yield db
>
>     crm.app.dependency_overrides[crm.get_db] = get_existing_db
>     client = ApiTestCase()
>     payload = {'lead_id': 3, 'body': 'Demo appointment confirmed'}
>     try:
>         first = await client.request('POST', '/messages', 1, user=3, idempotency_key='smoke-demo-3', payload=payload)
>         retry = await client.request('POST', '/messages', 1, user=3, idempotency_key='smoke-demo-3', payload=payload)
>         listed = await client.request('GET', '/messages', 1, query={'lead_id': 3})
>         assert first[0] == 200 and first == retry and listed == (200, [first[1]])
>         print('Existing database schema: two matching requests returned the same message, with one queued row.')
>     finally:
>         crm.app.dependency_overrides.pop(crm.get_db)
>         engine.dispose()
>
>
> with TemporaryDirectory() as directory:
>     database = Path(directory) / 'existing.db'
>     copyfile('crm.db', database)
>     asyncio.run(check_existing_schema(database))
> PY`
>
> </details>
</details>

Fixed duplicate queue entries on retry. Within a tenant, requests with the same `Idempotency-Key` and payload now return the original message ID, even when they arrive concurrently. Reusing the key with a different lead, channel, or body returns `409`. Deduplication requires a key. [app.py](./app.py:367)

**All 53 tests pass**, including 10 new tests for retries, concurrent requests, tenant isolation, and historical duplicate keys. Both concurrency cases passed 20 repeated runs each. A smoke test against a copy of the existing database confirmed that two matching requests produce one queue entry. [test_message_idempotency.py](./test_message_idempotency.py:31)

> test all of the apis

<details><summary>4 previous messages</summary>

> I’ll inventory the registered endpoints, run the full suite, and add tests for any routes the suite misses.
>
> <details><summary>Explored 3 files, a search, a list, ran 2 commands</summary>
>
> <details><summary>Explored a search, a list</summary>
>
> - Searched for `^@app\.|^def (create_lead|get_lead|list_messages)` in `app.py`
> - Listed files
>
> </details>
>
> - Ran `rg -n 'self\.request\(|^    async def test_|^    def test_' test_*.py api_test_support.py`
>
> - Ran `.venv/bin/python -B -m unittest discover -v`
>
> <details><summary>Explored 3 files</summary>
>
> - Read `./README.md`
> - Read `./api_test_support.py`
> - Read `./app.py`
>
> </details>
>
> </details>
>
> The existing 53 tests pass. I found three routes without automated coverage: lead creation, lead detail, and message listing. I’ll add tests for those and a workflow that exercises all ten endpoints against one temporary database.
>
> <details><summary>Created a file, ran 4 commands</summary>
>
> - Wrote `./test_crm_workflow.py` (+97 -0)
> - Ran `shasum -a 256 crm.db`
> - Ran `.venv/bin/python -B -m unittest discover -v`
> - Ran `.venv/bin/python -B - <<'PY'
> import unittest
> from unittest.mock import patch
>
> from fastapi.routing import APIRoute
> from starlette.routing import Match
>
> from app import app
> from test_crm_workflow import CrmWorkflowTests
>
> routes = [route for route in app.routes if isinstance(route, APIRoute)]
> expected = {(method, route.path) for route in routes for method in route.methods}
> visited = set()
> original = CrmWorkflowTests.request
>
> async def trace_request(self, method, path, *args, **kwargs):
>     for route in routes:
>         match, _ = route.matches({'type': 'http', 'path': path, 'method': method, 'root_path': ''})
>         if match is Match.FULL:
>             visited.add((method, route.path))
>             break
>     return await original(self, method, path, *args, **kwargs)
>
> with patch.object(CrmWorkflowTests, 'request', trace_request):
>     suite = unittest.TestSuite([CrmWorkflowTests('test_lead_workflow_through_all_ten_routes')])
>     result = unittest.TextTestRunner().run(suite)
>
> assert result.wasSuccessful()
> assert visited == expected, expected - visited
> print(f'Workflow reached {len(visited)} of {len(expected)} registered CRM endpoints.')
> for method, path in sorted(visited):
>     print(f'{method} {path}')
> PY`
> - Ran `.venv/bin/python -B - <<'PY'
> import asyncio
>
> import app as crm
> from test_crm_workflow import CrmWorkflowTests
>
>
> async def check_validation_edges(test):
>     status, body = await test.request('POST', '/leads', 999, payload={'name': 'Invalid tenant probe'})
>     with test.session() as db:
>         stored = status == 200 and db.get(crm.Lead, body['id']).tenant_id == 999
>     print(f'Lead creation with an unknown tenant: HTTP {status}; row persisted: {stored}.')
>
>     try:
>         status, _ = await test.request('GET', '/followups/due', 1, query={'within_minutes': 10_000_000_000})
>         print(f'Due follow-up polling with an out-of-range window: HTTP {status}.')
>     except OverflowError:
>         print('Due follow-up polling with an out-of-range window: unhandled datetime overflow (HTTP 500).')
>
>
> test = CrmWorkflowTests()
> test.setUp()
> try:
>     asyncio.run(check_validation_edges(test))
> finally:
>     test.doCleanups()
> PY`
>
> </details>
</details>

Tested all **10 CRM API endpoints**. All **58 automated tests passed**, including a workflow that creates and claims a lead, adds a note, schedules and polls a follow-up, then queues and lists a message. Tests ran against temporary SQLite databases. [Workflow tests](./test_crm_workflow.py:29)

Two additional validation checks exposed open bugs:

- `POST /leads` accepts an unknown tenant ID and saves the lead. [Lead creation](./app.py:213)
- `GET /followups/due` returns `500` when `within_minutes` exceeds the supported datetime range. [Due follow-ups](./app.py:354)

Run the suite with `.venv/bin/python -m unittest discover -v`.
