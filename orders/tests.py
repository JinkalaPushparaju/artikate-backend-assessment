"""
Section 1 tests.

These don't just assert the endpoint returns 200 - they assert the exact
query count, which is the actual evidence the assessment asks for
(the django-silk / debug-toolbar profiler numbers). assertNumQueries wraps
the request in a query counter, giving us a deterministic, CI-friendly stand
in for the profiler screenshot: it fails loudly the moment someone
reintroduces the N+1.
"""
from django.test import TestCase, Client
from django.urls import reverse

from .models import Customer, Order


class OrderSummaryQueryCountTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.customer = Customer.objects.create(name='Asha Rao', email='asha@example.com')
        for i in range(200):
            Order.objects.create(customer=self.customer, item_name=f'Item {i}', amount='9.99')

    def test_buggy_view_has_n_plus_one(self):
        # 1 query for the order list + 1 query for get_object_or_404
        # + 200 queries, one per order, to resolve order.customer
        with self.assertNumQueries(202):
            response = self.client.get(
                reverse('order-summary-buggy', args=[self.customer.id])
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['orders']), 200)

    def test_fixed_view_has_constant_queries(self):
        # 1 query for get_object_or_404 + 1 JOINed query for the order list,
        # regardless of how many orders exist.
        with self.assertNumQueries(2):
            response = self.client.get(
                reverse('order-summary', args=[self.customer.id])
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['orders']), 200)

    def test_fixed_and_buggy_views_return_identical_data(self):
        buggy = self.client.get(reverse('order-summary-buggy', args=[self.customer.id])).json()
        fixed = self.client.get(reverse('order-summary', args=[self.customer.id])).json()
        self.assertEqual(buggy, fixed)
