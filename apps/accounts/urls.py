from django.urls import path

from .agency_views import (
    AgencyMemberDetailView,
    AgencyMemberListView,
    AgencyRoleView,
)
from .credit_views import CreditBalanceView
from .delete_code_views import DeleteAccountCodeView
from .enterprise import EnterpriseLeadCreateView
from .growth_leads import GrowthLeadCreateView
from .plan_views import PlanAvailabilityView, PlanCatalogueView
from .settings_views import AccountBrandsView, AIUsageView, EmailPreferencesView, UsageDetailView
from .views import (
    AccountTypeView,
    CancelSubscriptionView,
    CancelTerminationView,
    CreateCheckoutSessionView,
    DeleteAccountView,
    DodoWebhookView,
    DownloadInvoiceView,
    InvoiceListView,
    PlanListView,
    PlanPricesView,
    ProfilePhotoView,
    ProfileView,
    SubscriptionStatusView,
    TerminateAccountView,
    UsageView,
    VerifyCheckoutView,
)

app_name = "accounts"

urlpatterns = [
    path("plans/", PlanListView.as_view(), name="plan-list"),
    path("payments/create-checkout/", CreateCheckoutSessionView.as_view(), name="create-checkout"),
    path("payments/plan-prices/", PlanPricesView.as_view(), name="plan-prices"),
    path("payments/plans/", PlanCatalogueView.as_view(), name="plan-catalogue"),
    path("payments/plans/availability/", PlanAvailabilityView.as_view(), name="plan-availability"),
    path("payments/status/", SubscriptionStatusView.as_view(), name="subscription-status"),
    path("payments/cancel/", CancelSubscriptionView.as_view(), name="cancel-subscription"),
    path("payments/usage/", UsageView.as_view(), name="usage"),
    path("payments/usage/detail/", UsageDetailView.as_view(), name="usage-detail"),
    path("payments/usage/ai/", AIUsageView.as_view(), name="usage-ai"),
    path("payments/credits/", CreditBalanceView.as_view(), name="credit-balance"),
    path("payments/invoice/", DownloadInvoiceView.as_view(), name="download-invoice"),
    path("payments/invoices/", InvoiceListView.as_view(), name="invoice-list"),
    path("payments/webhook/", DodoWebhookView.as_view(), name="dodo-webhook"),
    path("payments/verify-checkout/", VerifyCheckoutView.as_view(), name="verify-checkout"),
    path("account/terminate/", TerminateAccountView.as_view(), name="terminate-account"),
    path("account/cancel-termination/", CancelTerminationView.as_view(), name="cancel-termination"),
    path("account/delete/code/", DeleteAccountCodeView.as_view(), name="delete-account-code"),
    path("account/delete/", DeleteAccountView.as_view(), name="delete-account"),
    path("account/type/", AccountTypeView.as_view(), name="account-type"),
    path("account/brands/", AccountBrandsView.as_view(), name="account-brands"),
    path("account/emails/", EmailPreferencesView.as_view(), name="account-emails"),
    path("account/profile/", ProfileView.as_view(), name="profile"),
    path("account/profile/photo/", ProfilePhotoView.as_view(), name="profile-photo"),
    path("enterprise/lead/", EnterpriseLeadCreateView.as_view(), name="enterprise-lead"),
    path("growth-leads/", GrowthLeadCreateView.as_view(), name="growth-lead"),
    # Agency team management (role-based access)
    path("agency/role/", AgencyRoleView.as_view(), name="agency-role"),
    path("agency/members/", AgencyMemberListView.as_view(), name="agency-members"),
    path("agency/members/invite/", AgencyMemberListView.as_view(), name="agency-members-invite"),
    path("agency/members/<int:member_id>/", AgencyMemberDetailView.as_view(), name="agency-member-detail"),
]
