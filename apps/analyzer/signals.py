"""Analyzer receivers on other apps' models.

Lives in ``analyzer`` (not ``organizations``) because ``ScheduledAnalysis`` is an
analyzer model: analyzer already depends on organizations, and registering here
keeps that dependency pointing one way.
"""

from __future__ import annotations

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.organizations.models import Organization

from .enrollment import enroll_organization

logger = logging.getLogger("apps")


@receiver(post_save, sender=Organization, dispatch_uid="analyzer_enroll_weekly_analysis")
def enroll_weekly_analysis(sender, instance: Organization, created: bool, **kwargs) -> None:
    """Give every new brand a weekly analysis schedule.

    A signal rather than a call in each creation path: brands are created in more
    than one place (the organizations serializer and the integrations connect
    flow), and this is the one choke point that a future third path can't miss.

    Never raises. The receiver runs inside the org-creation transaction, so
    letting an exception escape would fail the user's brand creation over a
    scheduling side-effect — enrollment is recoverable (the backfill command
    re-runs it), brand creation is not.
    """
    if not created:
        return
    try:
        enroll_organization(instance)
    except Exception:
        logger.exception("weekly analysis enrollment failed for org %s", instance.pk)


@receiver(post_save, sender=Organization, dispatch_uid="analyzer_sync_schedule_with_brand")
def sync_schedule_with_brand(sender, instance: Organization, created: bool, **kwargs) -> None:
    """Keep the brand's analysis schedule pointed at its current website and name.

    A schedule stores its own copy of the address it analyses. Without this, a
    brand whose website was changed would keep being re-analysed at the old one.
    One UPDATE that touches nothing when the copy already matches. Never raises,
    for the same reason as enrollment: a schedule detail must not fail a save.
    """
    if created:
        return
    from django.db.models import Q

    from .models import ScheduledAnalysis

    try:
        ScheduledAnalysis.objects.filter(organization=instance).filter(
            ~Q(url=instance.url) | ~Q(brand_name=instance.name)
        ).update(url=instance.url, brand_name=instance.name)
    except Exception:
        logger.exception("schedule sync failed for org %s", instance.pk)


def _return_order_credits(sender, instance, **kwargs) -> None:
    """An order that ends without delivery (rejected, cancelled, refunded) gives
    its credits back, whoever closed it: the customer, staff, a vendor or a
    provider poll. Idempotent, so repeated saves return them once."""
    from .services.marketplace import release_closed_order

    try:
        release_closed_order(instance)
    except Exception:
        logger.exception("marketplace: returning credits failed for order %s", instance.pk)


def _connect_order_credits() -> None:
    from .models import BacklinkOrder

    post_save.connect(
        _return_order_credits, sender=BacklinkOrder, dispatch_uid="analyzer_return_order_credits"
    )


_connect_order_credits()
