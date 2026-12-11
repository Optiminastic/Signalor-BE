"""Public routes for vendors' private work-request links (no account; the link is the key).

The secret travels in the ``X-Vendor-Token`` header, never in the path, so it can't end up
in access logs, error logs or referrers."""

from django.urls import path

from .views.vendor_requests import VendorPublicItemView, VendorPublicRequestView

app_name = "vendor_requests"

urlpatterns = [
    path("", VendorPublicRequestView.as_view(), name="request"),
    path("items/<int:item_id>/", VendorPublicItemView.as_view(), name="item"),
]
