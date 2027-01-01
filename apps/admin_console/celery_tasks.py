"""Background jobs of the admin console, run by the ``worker`` container (``config.celery``)."""

from __future__ import annotations

from celery import shared_task
from django.db import close_old_connections


@shared_task(name="admin_console.delete_customer")
def delete_customer_task(email: str, actor_email: str, reason: str, ip: str | None) -> None:
    from .services.delete_user import run_deletion

    close_old_connections()
    run_deletion(email, actor_email, reason, ip)
