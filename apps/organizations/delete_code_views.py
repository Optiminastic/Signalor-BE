from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.accounts.delete_code_responses import send_code
from apps.accounts.delete_codes import org_purpose
from core.auth.identity import resolve_request_email

from . import access
from .models import Organization
from .views import _refusal


class OrganizationDeleteCodeView(APIView):
    """POST /api/organizations/<id>/delete-code/ - email the owner a code to delete this brand.

    Gated exactly like the delete itself: a caller who may not delete the brand
    gets the same answer as for a brand that does not exist, and no email is sent.
    """

    permission_classes = [AllowAny]

    def post(self, request, pk):
        org = Organization.objects.filter(pk=pk).first()
        refusal = _refusal(request, org, access.may_delete)
        if refusal is not None:
            return refusal
        email, _ = resolve_request_email(request, require_verified=True)
        return send_code(email, org_purpose(org.pk), f"the brand {org.name}")
