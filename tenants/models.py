from django.db import models
from .managers import TenantManager


class Tenant(models.Model):
    name = models.CharField(max_length=120, unique=True)
    subdomain = models.CharField(max_length=120, unique=True)

    def __str__(self):
        return self.name


class TenantOrder(models.Model):
    """
    Mirrors the scaffold in the brief: a model whose default manager
    auto-scopes to whatever tenant is bound in the current request/context.
    """
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    reference = models.CharField(max_length=120)
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    objects = TenantManager()

    def __str__(self):
        return self.reference
