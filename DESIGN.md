# DESIGN.md — Section 2: Rate-Limited Async Job Queue

## Problem shape

200 emails/minute hard limit from the provider. Bursts of 2,000 requests
in under 10 seconds during flash sales. Must not lose jobs if a worker
crashes mid-run. Must retry failures without manual intervention.

## Architecture choice: Celery + Redis

Considered three options.

**Celery + Redis (chosen).** Celery gives production-grade retry/backoff,
task acknowledgement semantics, and a dead-letter path essentially for
free via decorator config (`autoretry_for`, `retry_backoff`, `acks_late`).
Redis as the broker is fast, already needed for the rate limiter itself,
and its sorted-set/atomic-script primitives are exactly what a sliding
window rate limiter needs — one moving part instead of two.

**Django Q.** Simpler to set up (no separate broker process, can run
against the Django ORM as the queue backend), but weaker retry/backoff
controls and a smaller ecosystem for the "don't lose jobs on crash"
guarantee this brief specifically asks for. Reasonable choice for a
smaller app; not the right trade-off here given the explicit crash-safety
and backoff requirements.

**Custom implementation (e.g. a Postgres-backed queue table with
`SELECT ... FOR UPDATE SKIP LOCKED`).** Full control, no new
infrastructure if Postgres is already there. But it means re-implementing
retry counting, backoff scheduling, and worker-crash recovery by hand —
exactly the code Celery already provides and has hardened over years.
Not justified unless there's a hard constraint against running Redis.

**What this sacrifices:** an extra moving part (Redis + a Celery worker
process) versus Django Q's simpler footprint. Worth it here because the
brief's crash-safety and backoff requirements are non-negotiable and
Celery is the option that satisfies them with the least custom code.

## Rate limiter: sliding window over token bucket / fixed window

Implemented in `queue_app/rate_limiter.py`. See that file's docstring for
the full comparison; short version:

- **Fixed window** (`INCR` + `EXPIRE`) is simplest but allows up to 2x the
  limit across a window boundary — unacceptable given the burst scenario
  in the brief.
- **Token bucket** (`DECR` + `TTL`) is cheaper and smooths bursts nicely,
  but is harder to verify precisely against "never exceed N in any
  rolling window," which is the literal requirement here.
- **Sliding window log** (Redis sorted set, `ZADD`/`ZREMRANGEBYSCORE`/
  `ZCARD`) gives an exact, testable answer to "how many calls happened in
  the last N seconds," at the cost of one sorted-set entry per admitted
  call within the window (bounded by `limit`, so at most 200 entries per
  key here — trivial memory cost).

**Atomicity:** the evict → count → conditionally-add sequence runs as a
single Redis Lua script (`EVAL`), not a pipeline. A pipeline only
guarantees that its commands execute atomically as a batch; it can't make
a *decision* between two of its own commands (add only if under the
limit) without a second round trip, which reopens a race between
concurrent callers. A Lua script runs server-side as one indivisible
step — no other client can interleave a `ZCARD` between our count and our
`ZADD`. This is the standard, correct way to implement check-and-increment
atomically in Redis.

**Redis failure mode:** `RateLimiter.allow()` lets `redis.RedisError`
propagate rather than catching it. This is a deliberate **fail-closed**
choice — if Redis is down, we'd rather Celery's own retry/backoff hold the
email task back and retry later than silently let every email through
uncounted and risk the provider suspending the account for exceeding
200/min. A system that can tolerate occasionally under-delivering (rather
than over-delivering) could instead catch `RedisError` at the call site
and fail open; that's a one-line change at the call site, not in
`RateLimiter` itself, so the policy stays a caller decision.

## Crash safety: `acks_late=True`

Set globally (`CELERY_TASK_ACKS_LATE`) and per-task for clarity. This
means the broker only removes a message from the queue after the task
function *returns* — not the moment a worker picks it up. See
`ANSWERS.md` for the full SIGKILL discussion, including the idempotency
trade-off this introduces (a job can run twice if the worker dies after
sending but before acking).

## Retry / dead-letter

`autoretry_for=(DeliveryError,)` with `retry_backoff=True`,
`retry_backoff_max=60`, `retry_jitter=True`, `max_retries=5`. On the 5th
exhausted retry, Celery's `on_failure` hook (`EmailTask.on_failure`) pushes
the job onto a dead-letter queue rather than dropping it. In this
submission that's an in-memory list for testability
(`queue_app/tasks.py::DEAD_LETTER_QUEUE`); in production it would be a
Redis list (`RPUSH`) or a dedicated `FailedJob` DB table so it survives a
process restart and is queryable/replayable by an operator.

## What this doesn't handle

- No idempotency key on the email send itself, so a worker crash between
  "provider accepted the email" and "Celery acks the message" can cause a
  duplicate send. A real system would pass an idempotency key to the
  provider (most transactional email APIs support one) so a duplicate
  send is deduplicated provider-side.
- The rate limiter is per-process-config, not dynamically reconfigurable;
  changing the 200/min limit means a deploy, not a runtime config change.
- Dead-lettered jobs aren't automatically replayed — an operator has to
  act on them. That's intentional (silent auto-replay of a permanently
  failing job can mask a real problem, e.g. a malformed address), but a
  replay tool/command would be a reasonable next addition.
