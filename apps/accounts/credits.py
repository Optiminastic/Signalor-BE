"""Credit wallet: balance, plan grants, order holds and releases, staff adjustments.

All arithmetic is deterministic and happens inside one transaction with the
wallet row locked, so two concurrent orders can never spend the same credits.
Automatic entries carry a reference (payment id, order id) that the ledger's
unique constraint turns into an idempotency key.
"""

from __future__ import annotations

import logging
import math

from django.conf import settings
from django.db import IntegrityError, transaction

from .models import CreditLedgerEntry, CreditWallet

logger = logging.getLogger(__name__)

Kind = CreditLedgerEntry.Kind
MAX_STAFF_ADJUSTMENT = 10_000_000


class InsufficientCredits(Exception):
    def __init__(self, balance: int, needed: int):
        super().__init__(f"Not enough credits: have {balance}, need {needed}.")
        self.balance = balance
        self.needed = needed


class PriceNotConvertible(Exception):
    pass


def _norm(email: str) -> str:
    return (email or "").strip().lower()


def balance(email: str) -> int:
    wallet = CreditWallet.objects.filter(email=_norm(email)).first()
    return wallet.balance if wallet else 0


def credits_for_price(price_cents: int, currency: str) -> int:
    """Credits a customer pays for a catalogue price. Rounded up, so we never undercharge."""
    rate = settings.CREDIT_FX_TO_INR.get((currency or "").upper())
    if rate is None:
        raise PriceNotConvertible(f"No rupee rate for {currency!r}.")
    rupees = (int(price_cents) / 100) * rate
    return max(1, math.ceil(rupees / settings.CREDIT_VALUE_INR)) if price_cents > 0 else 0


def _apply(
    email: str, delta: int, kind: str, *, reference: str = "", note: str = "", actor: str = ""
) -> CreditLedgerEntry | None:
    """Change a wallet by ``delta`` and append the ledger row, atomically.

    Returns the new entry, or ``None`` if an entry with this (kind, reference)
    already exists (a replay). Raises InsufficientCredits if a debit would take
    the balance below zero.
    """
    email = _norm(email)
    if not email:
        raise ValueError("A wallet needs an email.")
    if reference and CreditLedgerEntry.objects.filter(kind=kind, reference=reference).exists():
        return None
    try:
        with transaction.atomic():
            wallet, _ = CreditWallet.objects.get_or_create(email=email)
            wallet = CreditWallet.objects.select_for_update().get(pk=wallet.pk)
            new_balance = wallet.balance + delta
            if new_balance < 0:
                raise InsufficientCredits(wallet.balance, -delta)
            wallet.balance = new_balance
            wallet.save(update_fields=["balance", "updated_at"])
            return CreditLedgerEntry.objects.create(
                wallet=wallet,
                kind=kind,
                delta=delta,
                balance_after=new_balance,
                reference=reference[:128],
                note=note[:500],
                actor_email=_norm(actor),
            )
    except IntegrityError:
        # A concurrent call with the same (kind, reference) won the race.
        if reference and CreditLedgerEntry.objects.filter(kind=kind, reference=reference).exists():
            return None
        raise


def grant_plan_credits(email: str, plan: str, payment_id: str) -> CreditLedgerEntry | None:
    """Add the plan's credits for one successful payment. No-op for 0 or a replayed payment."""
    amount = int(settings.PLAN_MONTHLY_CREDITS.get(plan or "", 0) or 0)
    if amount <= 0 or not payment_id:
        return None
    return _apply(email, amount, Kind.PLAN_GRANT, reference=f"payment:{payment_id}", note=f"{plan} plan")


def hold_for_order(email: str, order_id: int | str, amount: int) -> CreditLedgerEntry | None:
    """Take an order's credits from the wallet. Raises InsufficientCredits."""
    if amount <= 0:
        raise ValueError("An order hold must be positive.")
    return _apply(email, -amount, Kind.ORDER_HOLD, reference=f"order:{order_id}", note="Backlink order")


def release_for_order(order_id: int | str, note: str = "Order not delivered") -> CreditLedgerEntry | None:
    """Return a held order's credits. Idempotent; a no-op if nothing was held."""
    hold = (
        CreditLedgerEntry.objects.filter(kind=Kind.ORDER_HOLD, reference=f"order:{order_id}")
        .select_related("wallet")
        .first()
    )
    if hold is None:
        return None
    return _apply(
        hold.wallet.email, -hold.delta, Kind.ORDER_RELEASE, reference=f"order:{order_id}", note=note
    )


def adjust_by_staff(email: str, delta: int, *, reason: str, actor: str) -> CreditLedgerEntry:
    """A staff grant (positive) or removal (negative), with a required reason."""
    if not delta or abs(delta) > MAX_STAFF_ADJUSTMENT:
        raise ValueError("Adjustment must be a non-zero number of credits within limits.")
    if not (reason or "").strip():
        raise ValueError("A reason is required.")
    entry = _apply(email, delta, Kind.STAFF_ADJUSTMENT, note=reason.strip(), actor=actor)
    assert entry is not None  # staff entries carry no reference, so never a replay
    return entry


def _orders(entries: list[CreditLedgerEntry]) -> dict[str, dict]:
    """The backlink orders behind ledger entries, by reference ("order:12")."""
    from apps.analyzer.models import BacklinkOrder

    ids = [e.reference.removeprefix("order:") for e in entries if e.reference.startswith("order:")]
    rows = BacklinkOrder.objects.filter(id__in=[i for i in ids if i.isdigit()]).select_related(
        "product", "analysis_run__organization"
    )
    out = {}
    for order in rows:
        brand = order.analysis_run.organization if order.analysis_run_id else None
        out[f"order:{order.id}"] = {
            "id": order.id,
            "domain": order.product.domain,
            "status": order.get_status_display(),
            "brand_name": brand.name if brand else "",
            "brand_slug": brand.slug if brand else "",
        }
    return out


def history(email: str, limit: int = 50) -> list[dict]:
    entries = list(CreditLedgerEntry.objects.filter(wallet__email=_norm(email))[: max(1, min(limit, 200))])
    orders = _orders(entries)
    return [
        {
            "id": e.id,
            "kind": e.kind,
            "kind_label": e.get_kind_display(),
            "delta": e.delta,
            "balance_after": e.balance_after,
            "note": e.note,
            "created_at": e.created_at.isoformat(),
            "order": orders.get(e.reference),
            "payment_id": e.reference.removeprefix("payment:") if e.reference.startswith("payment:") else "",
        }
        for e in entries
    ]
