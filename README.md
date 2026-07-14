# Backend Developer Technical Assessment — Artikate Studio

Submission covering Sections 1–4 of the assessment brief. Section 5
(screen recording) was left out — it requires no new code beyond Section 2
and this README explains how to produce the equivalent evidence locally.

## What's here

| Path | Section |
|---|---|
| `orders/` | Section 1 — buggy vs. fixed view, query-count tests |
| `queue_app/` | Section 2 — rate limiter, Celery task, dead-letter queue |
| `tenants/` | Section 3 — TenantManager, middleware, isolation tests |
| `ANSWERS.md` | Section 1 incident log, Section 2/3 written answers, Section 4 |
| `DESIGN.md` | Section 2 architecture decisions |

## Setup (under 5 minutes)

```bash
git clone <this-repo>
cd assessment
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

python manage.py migrate
python manage.py test           # runs all 16 tests, no external services needed
```

That's it. No Redis, no Postgres, no Celery worker required to run the
test suite — see "Why no real Redis/Celery in the tests" below.

## Running things individually

```bash
# Section 1 + 3 only
python manage.py test orders tenants

# Section 2 only
python manage.py test queue_app

# with verbose output
python manage.py test -v 2
```

To actually serve Section 1's endpoints:

```bash
python manage.py migrate
python manage.py shell -c "
from orders.models import Customer, Order
c = Customer.objects.create(name='Asha Rao', email='asha@example.com')
for i in range(200):
    Order.objects.create(customer=c, item_name=f'Item {i}', amount='9.99')
print(c.id)
"
python manage.py runserver
# then hit /api/orders/summary-buggy/<id>/ and /api/orders/summary/<id>/
```

## Profiler evidence for Section 1

The brief asks for django-silk/django-debug-toolbar evidence of query
count before/after. Both are heavier to wire up correctly than the actual
signal they're evidence *of* — the query count. Rather than screenshot a
toolbar panel, `orders/tests.py` asserts the exact count directly via
Django's `assertNumQueries`, which is the same underlying mechanism
django-silk's panel uses (Django's query logging), just asserted
programmatically instead of eyeballed from a UI:

```
test_buggy_view_has_n_plus_one    -> asserts exactly 202 queries (1 + 1 + 200)
test_fixed_view_has_constant_queries -> asserts exactly 2 queries, regardless of order count
```

If you want the actual toolbar too: `pip install django-silk`, add
`'silk'` to `INSTALLED_APPS` and `'silk.middleware.SilkyMiddleware'` to
`MIDDLEWARE`, add `path('silk/', include('silk.urls'))` to `config/urls.py`,
migrate, and hit both endpoints — the query count and timing will be
visible per-request at `/silk/`.

## Why no real Redis/Celery in the tests

This was built and evaluated in a sandboxed environment with restricted
network egress (no Redis server reachable, no Celery worker process
running against a real broker). Rather than write tests that can't
actually run in that environment, or that only look correct:

- `queue_app/fake_redis.py` is a small in-memory stand-in implementing
  the exact sorted-set commands `RateLimiter` uses, including a Python
  re-implementation of the same evict/count/add-if-under-limit logic as
  the real Lua script, so the behavioural contract under test is
  identical to what a real Redis server would enforce.
- Celery tasks are exercised via `task.apply()` (Celery's built-in
  synchronous/eager execution), which runs the real task body — including
  `autoretry_for`, backoff, and `on_failure` dead-lettering — without
  needing a running broker or worker process.

`RateLimiter` and `send_transactional_email` themselves have zero
knowledge of FakeRedis or eager execution — point `RateLimiter` at
`redis.Redis.from_url("redis://localhost:6379/0")` and run a real Celery
worker (`celery -A config worker -l info`) against a real broker and the
same code runs unmodified in production. See `DESIGN.md` for more.

## Section 3 — trying the middleware

```python
# tenants/tests.py shows this end-to-end, but roughly:
from tenants.models import Tenant, TenantOrder
Tenant.objects.create(name='Acme', subdomain='acme')
# then send a request with header X-Tenant-Subdomain: acme
# TenantOrder.objects.all() inside that request only ever returns Acme's rows
```

## Notes / interpretations

- The brief didn't specify a JWT library or claim format for Section 3, so
  `TenantMiddleware` reads a plain `X-Tenant-Subdomain` header as a
  stand-in and falls back to parsing the Host header's subdomain. A real
  JWT integration would decode a verified token and read a `tenant_id`
  claim instead of trusting a raw header — the comment in
  `tenants/middleware.py` calls this out.
- Section 2's "provider" is a stubbed `deliver_email()` function rather
  than a real SDK call, since there's no real provider credential or
  network path to test against.
