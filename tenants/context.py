"""
Section 3 — tenant context storage.

We use contextvars.ContextVar instead of threading.local(). This matters
specifically because Django can run under ASGI with async views, where a
single OS thread's event loop interleaves many concurrent requests as
coroutines. threading.local() is keyed per-thread, not per-coroutine/task,
so if request A sets the tenant, awaits something (yielding control), and
request B runs on the *same thread* in the gap, B would see A's tenant - a
cross-tenant data leak. contextvars.ContextVar is copied per async Task by
asyncio, so each concurrent request keeps its own isolated value even when
they share a thread. It also works correctly, unmodified, for sync WSGI
requests (one thread per request), so this one primitive is safe for both.
"""
import contextvars

_current_tenant = contextvars.ContextVar('current_tenant', default=None)


def set_current_tenant(tenant):
    return _current_tenant.set(tenant)


def get_current_tenant():
    return _current_tenant.get()


def reset_current_tenant(token):
    _current_tenant.reset(token)
