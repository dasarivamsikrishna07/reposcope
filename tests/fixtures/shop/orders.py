"""Order handling."""
import logging
from decimal import Decimal

from . import pricing
from .models import Order as OrderModel, Customer
from ..core.errors import ValidationError

try:
    import ujson as json
except ImportError:
    import json

log = logging.getLogger(__name__)


class OrderService(BaseService):
    """Creates and prices orders."""

    def create(self, customer: Customer, items: list) -> OrderModel:
        """Create an order."""
        self.validate(items)
        total = pricing.total(items)
        order = OrderModel(customer=customer, total=Decimal(total))
        log.info("created %s", json.dumps({"id": order.id}))
        return order

    @staticmethod
    def validate(items):
        if not items:
            raise ValidationError("empty")

        def helper():
            return self_check()

        return helper()


def checkout(customer):
    return OrderService().create(customer, []).save()
