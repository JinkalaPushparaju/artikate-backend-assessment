from django.urls import path
from . import views

urlpatterns = [
    path('summary/<int:customer_id>/', views.order_summary, name='order-summary'),
    path('summary-buggy/<int:customer_id>/', views.order_summary_buggy, name='order-summary-buggy'),
]
