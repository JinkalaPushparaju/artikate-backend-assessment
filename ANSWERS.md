# ANSWERS.md

## Section 1 — Incident Investigation Log

**Symptom:** `/api/orders/summary/` went from ~80ms to 30s+ timeouts, only
for users with 200+ orders, after a routine deploy. No code change to that
view.

**What I checked first — the deploy diff.** "No code change to that view"
in the brief is the key clue: if the view itself is unchanged, the
regression is either (a) a change elsewhere that altered how the view's
queryset resolves (e.g. a changed `related_name`, a removed
`select_related` somewhere shared, a model field change), or (b) a change
in *data volume/shape* that exposed a pre-existing inefficiency that
simply hadn't been triggered by real traffic yet. Since the brief says it
only affects users with 200+ orders, this smells like (b): the bug was
always there, and a "routine deploy" that changed something unrelated
(e.g. bumped a dependency, changed a serializer default, or simply
happened to coincide with users crossing the 200-order threshold) doesn't
have to be the direct cause. This distinction matters because it changes
where I look next.

**Second — query count, not query time.** An 80ms → 30s regression that's
proportional to order count (not a flat slowdown) is the signature of a
per-row query cost, not a single slow query. A single missing index would
make *one* query slow, at any order count — not scale linearly with the
number of orders in that request. That ruled out "missing index" as the
primary cause before writing any code.

**Third — reproduced the shape of the bug.** Wrote `order_summary_buggy`
(`orders/views.py`) as a queryset that loops over `Order.objects.filter(...)`
and reads `order.customer.name`/`order.customer.email` inside the loop
without `select_related`. Confirmed with `assertNumQueries` that this
fires exactly 202 queries for 200 orders (1 for the customer lookup, 1 for
the order list, 200 for the per-row `order.customer` access) — one query
per order, growing linearly with order count. That matches the reported
symptom exactly: fine at low order counts, catastrophic at 200+.

**Root cause category: N+1 query problem.** Specifically: Django's ORM is
lazy — accessing a `ForeignKey` attribute that wasn't pre-fetched
(`order.customer`) triggers a fresh `SELECT` at access time if it isn't
already in the instance's cache. A loop that touches a related object per
row turns "1 query for N rows" into "N+1 queries."

**Fix:** add `.select_related('customer')` to the queryset
(`order_summary` in `orders/views.py`). At the database level this turns
the ORM's query into a single `SELECT ... FROM orders_order INNER JOIN
orders_customer ON ...` — one round trip, with the customer columns
already present in each returned row. At the ORM level, Django populates
`order._customer_cache` (or the equivalent forward-FK cache) directly from
the joined row when the queryset executes, so `order.customer` returns the
already-loaded object instead of issuing a new query. Verified via
`assertNumQueries(2)` — constant regardless of order count (1 query for
`get_object_or_404`, 1 JOINed query for the order list).

**Profiler evidence:** see `orders/tests.py::OrderSummaryQueryCountTests`
— `test_buggy_view_has_n_plus_one` asserts 202 queries, and
`test_fixed_view_has_constant_queries` asserts 2, both against the same
200-order fixture. README.md has instructions for wiring up
django-silk for a live UI view of the same evidence.

---

## Section 2 — Written Answer: SIGKILL and in-flight tasks

`acks_late=True` means a task's message stays in the Redis queue,
unacknowledged, until the task function *returns successfully* (or Celery
gives up on it after `max_retries`). If a worker process is `SIGKILL`'d
while executing a task:

- The task never returns, so it's never acked.
- The message becomes "visible" again to other workers once Redis's
  visibility/broker-transport-level timeout for unacked messages elapses
  (or immediately, depending on broker transport configuration), and
  another worker (or the same one, once restarted) picks it up and runs it
  from the start.
- **This means a task can run twice** if the worker was killed *after* the
  side effect (sending the email) happened but *before* the ack was
  recorded. `acks_late` trades "never lose a job" for "a job might run
  more than once" — it does not give exactly-once execution, only
  at-least-once.

**How this implementation handles it:** it doesn't fully solve the
duplicate-send risk — that's called out explicitly in `DESIGN.md`'s "What
this doesn't handle" section, because solving it properly requires an
idempotency key at the *email provider*, not just at the queue layer (the
provider needs to recognize "I already sent this exact email" even if
Celery asks it to send twice). What `acks_late=True` does guarantee, which
is what the brief actually asks for, is that a crashed worker never
silently *drops* a job — worst case is an occasional duplicate send, never
a lost one. The alternative, `acks_late=False` (the Celery default),
acks the message the moment a worker *receives* it, before running it —
so a SIGKILL between receipt and completion loses the job outright. That
trade-off (duplicate-safe email sends are recoverable; lost order
confirmations are not) is why `acks_late=True` is the right default for
this use case specifically.

---

## Section 3 — Written Answer: async and thread-local tenant scoping

`threading.local()` stores one value per OS thread. Under WSGI (classic
sync Django), that's fine — each request is handled start-to-finish by one
thread, so a thread-local tenant value never crosses requests.

Under ASGI with async views, Django can run many requests concurrently on
a *single* OS thread, as interleaved coroutines inside one event loop. If
request A's async view sets `thread_local.tenant = tenant_a`, then hits an
`await` (e.g. an async DB call or `await some_api_call()`), control can
yield back to the event loop, which may then run a chunk of request B's
coroutine *on that same thread* before request A resumes. If B also reads
or writes `thread_local.tenant`, A resumes seeing B's tenant (or B
overwrites A's) — a cross-tenant data leak, and a nondeterministic one
that's hard to reproduce because it depends on scheduling.

**Fix used in this submission:** `contextvars.ContextVar`
(`tenants/context.py`), not `threading.local()`. `ContextVar` is
integrated with Python's `asyncio` `Task` model: when a new `Task` is
created, it captures a *copy* of the current `Context` (including
whatever `ContextVar` values are set), and mutations inside one task's
copy are invisible to other tasks, even ones sharing the same thread. So
two concurrently-interleaved requests each get their own isolated tenant
value, correctly, without any extra locking or per-request thread
allocation. It also degrades gracefully to correct behavior under
classic sync/WSGI (one thread per request) with no special-casing — which
is why it's used unconditionally here rather than only in an async code
path.

One caveat worth naming: `ContextVar` correctness for "isolated per
concurrent request" specifically relies on each request being its own
`asyncio.Task` (true for Django's ASGI handler) — code that manually
spawns bare threads or manually shares a `Context` across tasks can still
reintroduce the same class of leak. The middleware in this submission also
resets the value in a `finally` block (`reset_current_tenant`) rather than
just overwriting it, so a value can't linger and be read by unrelated code
that runs later on the same context after the request should be done.

---

## Section 4 — Written Architecture Review

*(2 of 3, as permitted by the brief)*

### Question B — Pagination Trade-offs

Offset pagination (`LIMIT 20 OFFSET 4000`) is simple and lets a client
jump to an arbitrary page, but has two real problems at scale. First,
database cost: most engines execute an offset by scanning and discarding
the first N rows before returning the next page, so `OFFSET 4000` isn't
free — it gets linearly more expensive the deeper a client pages, and on
a 10,000-row table with concurrent writes this scan cost shows up as
increasing p95 latency the further into the list a user scrolls. Second,
and more subtly damaging for mobile infinite scroll specifically: offset
pagination is defined relative to *row position*, not row identity. If a
row is inserted or deleted between two page requests (very likely on a
live "orders" table), every row after that point shifts position by one.
A user scrolling an infinite feed can see the same row twice, or silently
skip one entirely — not a crash, just quietly wrong data, which is worse
because nobody notices until a support ticket comes in.

Cursor pagination (`WHERE id > :last_seen_id ORDER BY id LIMIT 20`, using
an indexed, monotonically ordered column) fixes both: the database uses
the index to seek directly to the cursor position rather than scanning
past discarded rows, so cost per page stays roughly constant regardless of
depth; and because the cursor is a row identity, not a position, an
insert or delete elsewhere in the table doesn't shift what "next page"
means relative to what the client has already seen. The real cost is
losing "jump to page 47" — cursor pagination is inherently sequential,
which is exactly the trade-off Django REST Framework's
`CursorPagination` documents. For this brief's scenario — 10,000 records,
described as feeding an app, implicitly infinite-scroll-shaped — I'd
choose cursor pagination: the mutation-during-pagination correctness
problem and the deep-page scan cost both get worse specifically as the
table grows, while "jump to an arbitrary page" is a feature offset
pagination offers that this use case doesn't obviously need. I'd default
to offset pagination only for something like a small, rarely-mutated
admin table where "jump to page 12" genuinely matters and depth/mutation
risk are both low.

### Question C — File Upload Security

1. **Malicious file type disguised by extension/MIME.** A client-supplied
   `Content-Type` or filename extension is not proof of file content — an
   `.jpg` can contain a PHP payload. Mitigate by validating actual file
   content, not just the extension: read the file's magic bytes/signature
   server-side (e.g. via `python-magic` or Pillow's own format
   verification for images, which fails to open non-image bytes) rather
   than trusting `request.FILES['file'].content_type`, and reject
   anything that doesn't match an explicit allow-list.

2. **Path traversal via filename.** A filename like
   `../../settings.py` or an absolute path can escape the intended upload
   directory if the raw client-supplied name is used to build a
   filesystem path. Mitigate with Django's own `get_valid_filename()` and
   by never trusting the client's filename for the actual storage path —
   generate a server-side name (e.g. a UUID plus the validated extension)
   and store it via Django's `Storage` API, which already sanitizes paths,
   rather than raw `open()`/`os.path.join()` calls on user input.

3. **Stored payload later served as executable/HTML, enabling stored
   XSS or RCE.** If an uploaded file is later served from the same origin
   with the wrong `Content-Type`, a browser may execute it (e.g. an
   uploaded `.html` or `.svg` rendered inline). Mitigate by serving all
   user uploads from a separate domain/subdomain (or at minimum with
   `Content-Disposition: attachment` and an explicit, narrow
   `Content-Type` set server-side, not inferred from the file), and
   configuring `MEDIA_ROOT` outside any path a webserver would execute as
   code (never inside `STATIC_ROOT` or a Django app directory).

4. **Unbounded file size / decompression bombs.** A single huge upload,
   or a small zip/image that expands enormously on processing, can
   exhaust memory or disk. Mitigate with Django's
   `FILE_UPLOAD_MAX_MEMORY_SIZE` and `DATA_UPLOAD_MAX_MEMORY_SIZE`
   settings to cap request size before it's fully buffered, plus an
   explicit check on decompressed size before processing any
   archive/image (e.g. checking a zip's uncompressed size via its central
   directory before extracting, or capping Pillow's `Image.MAX_IMAGE_PIXELS`
   before calling `.load()`).

5. **Overwriting existing files / race conditions on filename
   collision.** Two uploads racing to the same generated name (or a
   client deliberately re-using a known filename) can overwrite another
   user's file or a file mid-read by another request. Mitigate by using
   Django's default `FileSystemStorage.get_available_name()` behavior (or
   an explicit UUID-per-upload naming scheme) so collisions can't happen,
   combined with per-tenant/per-user subdirectories so even a naming bug
   in one tenant's uploads can't collide with another's.
