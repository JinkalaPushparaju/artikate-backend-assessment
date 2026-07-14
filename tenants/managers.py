"""
Section 3 — automatic tenant scoping at the ORM layer.

TenantManager overrides get_queryset() so *every* entry point into the ORM
(.objects.all(), .objects.filter(...), .objects.get(...), even code that has
no idea tenants exist) is pre-filtered to the tenant bound to the current
request via contextvars. There is no way to "forget" the filter because the
filter isn't applied by call-site discipline - it's baked into what
.objects returns in the first place.

If no tenant is bound (e.g. a management command or a test running outside
a request), we fail closed: return Order.objects.none() rather than
silently returning every tenant's data. Bypassing that requires an explicit,
readable opt-in via `all_tenants()`, so any code that skips isolation is
obvious in a code review.
"""
from django.db import models
from .context import get_current_tenant


class TenantManager(models.Manager):
    def get_queryset(self):
        qs = super().get_queryset()
        tenant = get_current_tenant()
        if tenant is None:
            return qs.none()
        return qs.filter(tenant=tenant)

    def all_tenants(self):
        """Explicit, auditable escape hatch for admin/cross-tenant tooling."""
        return super().get_queryset()
