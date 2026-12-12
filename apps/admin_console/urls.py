from django.urls import path

from .views.auth import LoginView, MeView
from .views.business import (
    AIUsageAccountView,
    AIUsageView,
    BacklinkDomainBulkView,
    BacklinkDomainCreateView,
    BacklinkDomainDetailView,
    BacklinkDomainsView,
    BacklinkImportPreviewView,
    BacklinkMetricsRefreshView,
    BacklinksView,
    BacklinkVendorCreateView,
    CostsView,
    DailyMetricsView,
    FunnelView,
    GrowthView,
    HealthView,
    ProviderBalancesView,
    ReferralsView,
    RevenueView,
)
from .views.console import (
    AuditLogView,
    BrandListView,
    OverviewView,
    UserCreditHistoryView,
    UserDetailView,
    UserListView,
    UserOverrideDetailView,
    UserOverrideListView,
    UserUsageView,
)
from .views.credits import UserCreditsView
from .views.leads import LeadListView, LeadStatusView
from .views.operations import (
    AlertAcknowledgeView,
    AlertCheckView,
    AlertListView,
    BlockListView,
    DripView,
    ExportView,
    KillSwitchReleaseView,
    KillSwitchView,
    PartnerPayoutView,
    RetryRunView,
    StopRunView,
    UserNotesView,
)
from .views.team import (
    InviteAcceptView,
    InviteCreateView,
    InviteLookupView,
    InviteRevokeView,
    MemberRemoveView,
    TeamView,
)

app_name = "admin_console"

urlpatterns = [
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/me/", MeView.as_view(), name="me"),
    path("auth/invite/accept/", InviteAcceptView.as_view(), name="invite-accept"),
    path("auth/invite/<str:token>/", InviteLookupView.as_view(), name="invite-lookup"),
    path("team/", TeamView.as_view(), name="team"),
    path("team/invites/", InviteCreateView.as_view(), name="team-invite"),
    path("team/invites/<int:invite_id>/revoke/", InviteRevokeView.as_view(), name="team-invite-revoke"),
    path("team/members/<int:user_id>/remove/", MemberRemoveView.as_view(), name="team-member-remove"),
    path("overview/", OverviewView.as_view(), name="overview"),
    path("users/", UserListView.as_view(), name="users"),
    path("users/<str:email>/", UserDetailView.as_view(), name="user"),
    path("users/<str:email>/usage/", UserUsageView.as_view(), name="user-usage"),
    path("users/<str:email>/credit-history/", UserCreditHistoryView.as_view(), name="user-credit-history"),
    path("users/<str:email>/credits/", UserCreditsView.as_view(), name="user-credits"),
    path("users/<str:email>/overrides/", UserOverrideListView.as_view(), name="user-overrides"),
    path("users/<str:email>/notes/", UserNotesView.as_view(), name="user-notes"),
    path(
        "users/<str:email>/overrides/<str:limit_key>/", UserOverrideDetailView.as_view(), name="user-override"
    ),
    path("brands/", BrandListView.as_view(), name="brands"),
    path("leads/", LeadListView.as_view(), name="leads"),
    path("leads/<str:kind>/<int:lead_id>/status/", LeadStatusView.as_view(), name="lead-status"),
    path("audit-log/", AuditLogView.as_view(), name="audit-log"),
    path("costs/", CostsView.as_view(), name="costs"),
    path("revenue/", RevenueView.as_view(), name="revenue"),
    path("funnel/", FunnelView.as_view(), name="funnel"),
    path("metrics/daily/", DailyMetricsView.as_view(), name="metrics-daily"),
    path("health/", HealthView.as_view(), name="health"),
    path("providers/", ProviderBalancesView.as_view(), name="providers"),
    path("ai-usage/", AIUsageView.as_view(), name="ai-usage"),
    path("ai-usage/<str:email>/", AIUsageAccountView.as_view(), name="ai-usage-account"),
    path("backlinks/", BacklinksView.as_view(), name="backlinks"),
    path("backlinks/domains/", BacklinkDomainsView.as_view(), name="backlink-domains"),
    path("backlinks/vendors/", BacklinkVendorCreateView.as_view(), name="backlink-vendor-create"),
    path(
        "backlinks/vendors/<slug:slug>/domains/",
        BacklinkDomainCreateView.as_view(),
        name="backlink-domain-create",
    ),
    path(
        "backlinks/vendors/<slug:slug>/domains/bulk/",
        BacklinkDomainBulkView.as_view(),
        name="backlink-domain-bulk",
    ),
    path(
        "backlinks/vendors/<slug:slug>/domains/<int:pk>/",
        BacklinkDomainDetailView.as_view(),
        name="backlink-domain-detail",
    ),
    path(
        "backlinks/domains/import-preview/",
        BacklinkImportPreviewView.as_view(),
        name="backlink-import-preview",
    ),
    path("backlinks/metrics/refresh/", BacklinkMetricsRefreshView.as_view(), name="backlink-metrics-refresh"),
    path("growth/", GrowthView.as_view(), name="growth"),
    path("referrals/", ReferralsView.as_view(), name="referrals"),
    path("alerts/", AlertListView.as_view(), name="alerts"),
    path("alerts/check/", AlertCheckView.as_view(), name="alerts-check"),
    path("alerts/<int:alert_id>/acknowledge/", AlertAcknowledgeView.as_view(), name="alert-acknowledge"),
    path("blocks/", BlockListView.as_view(), name="blocks"),
    path("export/<str:dataset>/", ExportView.as_view(), name="export"),
    path("runs/<str:slug>/stop/", StopRunView.as_view(), name="run-stop"),
    path("growth/<str:slug>/kill-switch/", KillSwitchView.as_view(), name="kill-switch"),
    path(
        "growth/<str:slug>/kill-switch/release/", KillSwitchReleaseView.as_view(), name="kill-switch-release"
    ),
    path("runs/<str:slug>/retry/", RetryRunView.as_view(), name="run-retry"),
    path("partners/<str:code>/payouts/", PartnerPayoutView.as_view(), name="partner-payout"),
    path("drip/", DripView.as_view(), name="drip"),
]
