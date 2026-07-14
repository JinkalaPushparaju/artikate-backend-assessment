"""
Section 1 — Diagnose a Broken System.

`order_summary_buggy` reproduces the incident: it looks correct, but for a
customer with N orders it fires 1 query for the order list plus N additional
queries (one per order) to resolve `order.customer.name` in the loop, because
the queryset never joins the Customer table. That is the N+1 query pattern.
At ~200 orders this alone accounts for the 80ms -> 30s regression described
in the brief (200+ round trips to the DB instead of 1-2).

`order_summary` is the fix: a single `select_related('customer')` turns the
customer lookup into a SQL JOIN, so the whole view runs in 1 query total
regardless of how many orders the customer has.
"""
from django.http import JsonResponse
from django.shortcuts import get_object_or_404

from .models import Customer, Order


def order_summary_buggy(request, customer_id):
    customer = get_object_or_404(Customer, pk=customer_id)
    orders = Order.objects.filter(customer=customer)  # 1 query

    data = []
    for order in orders:  # N further queries: order.customer hits the DB each time
        data.append({
            'item': order.item_name,
            'amount': str(order.amount),
            'customer_name': order.customer.name,
            'customer_email': order.customer.email,
        })
    return JsonResponse({'orders': data})


def order_summary(request, customer_id):
    customer = get_object_or_404(Customer, pk=customer_id)
    orders = Order.objects.filter(customer=customer).select_related('customer')  # 1 query, JOINed

    data = []
    for order in orders:  # no extra queries: order.customer is already in memory
        data.append({
            'item': order.item_name,
            'amount': str(order.amount),
            'customer_name': order.customer.name,
            'customer_email': order.customer.email,
        })
    return JsonResponse({'orders': data})
