"""
Section 3 tests.

The point of these tests is to prove the *negative*: that there is no way,
short of the explicit all_tenants() escape hatch, to make tenant A's
manager return tenant B's rows - not just that the happy path filters
correctly.
"""
from django.test import TestCase, RequestFactory

from .models import Tenant, TenantOrder
from .context import set_current_tenant, reset_current_tenant
from .middleware import TenantMiddleware


class TenantIsolationTests(TestCase):
    def setUp(self):
        self.tenant_a = Tenant.objects.create(name='Acme', subdomain='acme')
        self.tenant_b = Tenant.objects.create(name='Globex', subdomain='globex')
        TenantOrder.objects.all_tenants().create(tenant=self.tenant_a, reference='A-1', amount='10.00')
        TenantOrder.objects.all_tenants().create(tenant=self.tenant_a, reference='A-2', amount='20.00')
        TenantOrder.objects.all_tenants().create(tenant=self.tenant_b, reference='B-1', amount='30.00')

    def test_objects_all_only_returns_bound_tenant(self):
        token = set_current_tenant(self.tenant_a)
        try:
            refs = set(TenantOrder.objects.all().values_list('reference', flat=True))
        finally:
            reset_current_tenant(token)
        self.assertEqual(refs, {'A-1', 'A-2'})
        self.assertNotIn('B-1', refs)

    def test_filter_cannot_be_used_to_reach_other_tenant(self):
        # Even an explicit filter naming tenant B's id must not leak tenant B's
        # row while tenant A is bound - the manager filter is ANDed in, not
        # replaced by caller-supplied filters.
        token = set_current_tenant(self.tenant_a)
        try:
            result = TenantOrder.objects.filter(tenant=self.tenant_b)
        finally:
            reset_current_tenant(token)
        self.assertEqual(list(result), [])

    def test_get_by_id_across_tenants_raises_does_not_exist(self):
        b_order = TenantOrder.objects.all_tenants().get(reference='B-1')
        token = set_current_tenant(self.tenant_a)
        try:
            with self.assertRaises(TenantOrder.DoesNotExist):
                TenantOrder.objects.get(pk=b_order.pk)
        finally:
            reset_current_tenant(token)

    def test_no_tenant_bound_returns_nothing_not_everything(self):
        # Fail closed: with no tenant context (e.g. a management command run
        # outside a request), the manager must not hand back every tenant's data.
        self.assertEqual(list(TenantOrder.objects.all()), [])

    def test_all_tenants_escape_hatch_is_explicit_and_unscoped(self):
        self.assertEqual(TenantOrder.objects.all_tenants().count(), 3)


class TenantMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.tenant = Tenant.objects.create(name='Acme', subdomain='acme')
        TenantOrder.objects.all_tenants().create(tenant=self.tenant, reference='A-1', amount='10.00')

    def test_middleware_binds_tenant_from_header_and_cleans_up(self):
        seen = {}

        def inner_view(request):
            from .context import get_current_tenant
            seen['tenant'] = get_current_tenant()
            seen['order_count'] = TenantOrder.objects.count()
            from django.http import HttpResponse
            return HttpResponse('ok')

        middleware = TenantMiddleware(inner_view)
        request = self.factory.get('/', HTTP_X_TENANT_SUBDOMAIN='acme')
        middleware(request)

        self.assertEqual(seen['tenant'], self.tenant)
        self.assertEqual(seen['order_count'], 1)

        # After the request finishes, context must be cleared - no leakage
        # into whatever runs next on this thread/task.
        from .context import get_current_tenant
        self.assertIsNone(get_current_tenant())

    def test_unknown_subdomain_resolves_to_no_tenant_not_a_crash(self):
        def inner_view(request):
            from django.http import HttpResponse
            return HttpResponse('ok')

        middleware = TenantMiddleware(inner_view)
        request = self.factory.get('/', HTTP_X_TENANT_SUBDOMAIN='does-not-exist')
        response = middleware(request)
        self.assertEqual(response.status_code, 200)
