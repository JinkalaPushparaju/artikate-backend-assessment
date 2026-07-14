"""
Section 3 — middleware that binds tenant context for the request lifecycle.

Tenant is resolved from (in order): an X-Tenant-Subdomain header (stand-in
for a real JWT claim - in production this would decode a verified JWT and
read a `tenant_id`/`tenant_slug` claim instead of trusting a raw header),
falling back to the subdomain of the Host header. The token from
ContextVar.set() is always reset in a `finally` block so a value can never
leak into whatever request/task reuses this thread or task next.
"""
from .context import set_current_tenant, reset_current_tenant
from .models import Tenant


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = self._resolve_tenant(request)
        token = set_current_tenant(tenant)
        try:
            response = self.get_response(request)
        finally:
            reset_current_tenant(token)
        return response

    def _resolve_tenant(self, request):
        header_value = request.headers.get('X-Tenant-Subdomain')
        if header_value:
            return Tenant.objects.filter(subdomain=header_value).first()

        host = request.get_host().split(':')[0]
        parts = host.split('.')
        if len(parts) > 2:
            return Tenant.objects.filter(subdomain=parts[0]).first()
        return None
