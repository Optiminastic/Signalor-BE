"""Vendor work requests.

Staff (console auth): /api/admin/backlinks/vendors/<slug>/requests/...
Vendor (private link, no account): /api/vendor-requests/<token>/...
"""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from shared.exceptions import ValidationError

from ..selectors import vendor_requests as sel
from ..serializers import first_error
from ..services import backlink_catalog, order_send
from ..services import vendor_requests as svc
from ..throttling import AdminConsoleActionThrottle
from ..vendor_models import VendorWorkItem
from .base import ConsoleAPIView, parse_page


def _actor(request) -> str:
    return request.user.email or request.user.get_username()


def _valid(serializer_cls, data) -> dict:
    body = serializer_cls(data=data)
    if not body.is_valid():
        raise ValidationError(first_error(body.errors))
    return body.validated_data


def _shared(shared: svc.Shared) -> dict:
    return {
        "id": shared.request.id,
        "link": shared.link,
        "emailed": shared.emailed,
        "expires_at": shared.request.expires_at,
    }


class _ActionView(ConsoleAPIView):
    def get_throttles(self):
        return [*super().get_throttles(), AdminConsoleActionThrottle()]


class CreateRequestSerializer(serializers.Serializer):
    order_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), min_length=1, max_length=svc.MAX_ITEMS
    )
    message = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    due_on = serializers.DateField(required=False, allow_null=True, default=None)
    contact_email = serializers.EmailField(required=False, allow_blank=True, default="")
    send_email = serializers.BooleanField(default=False)


class VendorRequestsView(ConsoleAPIView):
    """GET list + pickable orders; POST create a request (returns its link once)."""

    def get_throttles(self):
        extra = [AdminConsoleActionThrottle()] if self.request.method == "POST" else []
        return [*super().get_throttles(), *extra]

    def get(self, request, slug: str):
        return Response(sel.vendor_requests(slug[:40]))

    def post(self, request, slug: str):
        data = _valid(CreateRequestSerializer, request.data)
        shared = svc.create_request(slug[:40], data, actor=_actor(request), http_request=request)
        return Response(_shared(shared), status=status.HTTP_201_CREATED)


class VendorRequestDetailView(ConsoleAPIView):
    def get(self, request, slug: str, pk: int):
        return Response(sel.request_detail(slug[:40], pk))


class NewLinkSerializer(serializers.Serializer):
    send_email = serializers.BooleanField(default=False)


class VendorRequestNewLinkView(_ActionView):
    def post(self, request, slug: str, pk: int):
        data = _valid(NewLinkSerializer, request.data)
        shared = svc.new_link(
            slug[:40], pk, send_email=data["send_email"], actor=_actor(request), http_request=request
        )
        return Response(_shared(shared))


class VendorRequestCancelView(_ActionView):
    def post(self, request, slug: str, pk: int):
        svc.cancel_request(slug[:40], pk, actor=_actor(request), http_request=request)
        return Response(sel.request_detail(slug[:40], pk))


class ReviewSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=("approve", "send_back"))
    note = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")


class VendorItemReviewView(_ActionView):
    def post(self, request, slug: str, pk: int, item_id: int):
        data = _valid(ReviewSerializer, request.data)
        svc.review_item(
            slug[:40],
            pk,
            item_id,
            decision=data["decision"],
            note=data["note"].strip(),
            actor=_actor(request),
            http_request=request,
        )
        return Response(sel.request_detail(slug[:40], pk))


class ContactSerializer(serializers.Serializer):
    email = serializers.EmailField(allow_blank=True)


class VendorContactView(_ActionView):
    def put(self, request, slug: str):
        data = _valid(ContactSerializer, request.data)
        return Response(
            {
                "contact_email": svc.set_contact(
                    slug[:40], data["email"].lower(), actor=_actor(request), http_request=request
                )
            }
        )


class VendorActivityView(ConsoleAPIView):
    def get(self, request, slug: str):
        page, size = parse_page(request.query_params, default_size=30)
        raw = request.query_params.get("request")
        request_id = int(raw) if raw and raw.isdigit() else None
        return Response(sel.activity(slug[:40], request_id=request_id, page=page, size=size))


class VendorSwitchSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()


class VendorSwitchView(_ActionView):
    """PUT /backlinks/vendors/<slug>/enabled/ {enabled}: show or hide the vendor's domains."""

    def put(self, request, slug: str):
        data = _valid(VendorSwitchSerializer, request.data)
        return Response(
            backlink_catalog.set_enabled(slug[:40], data["enabled"], actor=_actor(request), request=request)
        )


class VendorOrdersView(ConsoleAPIView):
    """GET /backlinks/vendors/<slug>/orders/: an API vendor's orders waiting to be sent."""

    def get(self, request, slug: str):
        return Response({"orders": order_send.waiting_orders(slug[:40])})


class OrderSendView(_ActionView):
    """POST /backlinks/vendors/<slug>/orders/<pk>/send/: send it through the vendor's API, once."""

    def post(self, request, slug: str, pk: int):
        return Response(order_send.send_order(slug[:40], pk, actor=_actor(request), request=request))


class OrderOutcomeSerializer(serializers.Serializer):
    provider_order_id = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    not_placed = serializers.BooleanField(default=False)


class OrderOutcomeView(_ActionView):
    """POST .../orders/<pk>/outcome/: after an unclear send, record what the vendor did."""

    def post(self, request, slug: str, pk: int):
        data = _valid(OrderOutcomeSerializer, request.data)
        return Response(
            order_send.record_outcome(
                slug[:40],
                pk,
                provider_order_id=data["provider_order_id"],
                not_placed=data["not_placed"],
                actor=_actor(request),
                request=request,
            )
        )


# ---- vendor side ---------------------------------------------------------------------------


class VendorRequestThrottle(SimpleRateThrottle):
    """Per IP: the vendor has no account."""

    scope = "vendor_request"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class _VendorView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [VendorRequestThrottle]

    def vendor_request(self, request):
        return svc.request_for_token(request.headers.get("X-Vendor-Token", ""))


class VendorRowSerializer(serializers.Serializer):
    vendor_status = serializers.ChoiceField(
        choices=[c for c, _ in VendorWorkItem.VendorStatus.choices], allow_blank=True
    )
    live_url = serializers.URLField(max_length=2048, required=False, allow_blank=True, default="")
    published_on = serializers.DateField(required=False, allow_null=True, default=None)
    vendor_note = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")

    def validate_live_url(self, value: str) -> str:
        if value and not value.lower().startswith(("https://", "http://")):
            raise serializers.ValidationError("Use a full https:// link.")
        return value.strip()


class VendorPublicRequestView(_VendorView):
    def get(self, request):
        req = self.vendor_request(request)
        svc.record_open(req, request)
        return Response(sel.vendor_view(req))


class VendorPublicItemView(_VendorView):
    def post(self, request, item_id: int):
        req = self.vendor_request(request)
        data = _valid(VendorRowSerializer, request.data)
        data["vendor_note"] = data["vendor_note"].strip()
        item = svc.vendor_update(req, item_id, data, http_request=request)
        return Response(sel.vendor_item(item))
