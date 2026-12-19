from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email

from .delete_code_responses import send_code
from .delete_codes import ACCOUNT_PURPOSE


class DeleteAccountCodeView(APIView):
    """POST /api/account/delete/code/ - email the caller a code to delete their account."""

    permission_classes = [AllowAny]

    def post(self, request):
        email, err = resolve_request_email(request)
        if err:
            return err
        return send_code(email, ACCOUNT_PURPOSE, "your account")
