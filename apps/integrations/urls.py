from django.urls import path

from .sentry_views import SentryWebhookView
from .shopify_compliance import (
    ShopifyCustomerDataRequestWebhookView,
    ShopifyCustomerRedactWebhookView,
    ShopifyShopRedactWebhookView,
)
from .views import (
    GAAiPagesView,
    GAAuthURLView,
    GACallbackView,
    GADataView,
    GADisconnectView,
    GAPropertiesListView,
    GASelectPropertyView,
    GASyncView,
    GSCAuthURLView,
    GSCCallbackView,
    GSCCoverageView,
    GSCDataView,
    GSCDisconnectView,
    GSCSelectSiteView,
    GSCSitemapsView,
    GSCSitesListView,
    GSCSyncView,
    GSCUrlInspectView,
    IntegrationStatusView,
    LiveVisitorsView,
    ScoreTrafficCorrelationView,
    ShopifyAppUninstalledWebhookView,
    ShopifyAuthURLView,
    ShopifyBillingUpdateView,
    ShopifyCallbackView,
    ShopifyConnectView,
    ShopifyDataView,
    ShopifyDisconnectView,
    ShopifyLinkAppView,
    ShopifySyncView,
    SlackAuthURLView,
    SlackCallbackView,
    SlackChannelsView,
    SlackDisconnectView,
    SlackSelectChannelView,
    WooCommerceConnectView,
    WooCommerceDataView,
    WooCommerceDisconnectView,
    WooCommerceSyncView,
    WordPressCallbackView,
    WordPressConnectView,
    WordPressDataView,
    WordPressDisconnectView,
    WordPressSyncView,
)

app_name = "integrations"

urlpatterns = [
    # OAuth flow
    path(
        "google-analytics/auth-url/",
        GAAuthURLView.as_view(),
        name="ga-auth-url",
    ),
    path(
        "google-analytics/callback/",
        GACallbackView.as_view(),
        name="ga-callback",
    ),
    path(
        "google-analytics/disconnect/",
        GADisconnectView.as_view(),
        name="ga-disconnect",
    ),
    path(
        "google-analytics/properties/",
        GAPropertiesListView.as_view(),
        name="ga-properties",
    ),
    path(
        "google-analytics/select-property/",
        GASelectPropertyView.as_view(),
        name="ga-select-property",
    ),
    # Data sync
    path(
        "google-analytics/sync/",
        GASyncView.as_view(),
        name="ga-sync",
    ),
    path(
        "google-analytics/data/",
        GADataView.as_view(),
        name="ga-data",
    ),
    path(
        "google-analytics/ai-pages/",
        GAAiPagesView.as_view(),
        name="ga-ai-pages",
    ),
    # Top-bar live indicator: GA4 realtime + AI-crawler hits in one poll.
    path(
        "live-visitors/",
        LiveVisitorsView.as_view(),
        name="live-visitors",
    ),
    # Correlation
    path(
        "score-traffic-correlation/",
        ScoreTrafficCorrelationView.as_view(),
        name="score-traffic-correlation",
    ),
    # Google Search Console
    path(
        "google-search-console/auth-url/",
        GSCAuthURLView.as_view(),
        name="gsc-auth-url",
    ),
    path(
        "google-search-console/callback/",
        GSCCallbackView.as_view(),
        name="gsc-callback",
    ),
    path(
        "google-search-console/disconnect/",
        GSCDisconnectView.as_view(),
        name="gsc-disconnect",
    ),
    path(
        "google-search-console/sites/",
        GSCSitesListView.as_view(),
        name="gsc-sites",
    ),
    path(
        "google-search-console/select-site/",
        GSCSelectSiteView.as_view(),
        name="gsc-select-site",
    ),
    path(
        "google-search-console/sync/",
        GSCSyncView.as_view(),
        name="gsc-sync",
    ),
    path(
        "google-search-console/data/",
        GSCDataView.as_view(),
        name="gsc-data",
    ),
    path(
        "google-search-console/inspect/",
        GSCUrlInspectView.as_view(),
        name="gsc-inspect",
    ),
    path(
        "google-search-console/coverage/",
        GSCCoverageView.as_view(),
        name="gsc-coverage",
    ),
    path(
        "google-search-console/sitemaps/",
        GSCSitemapsView.as_view(),
        name="gsc-sitemaps",
    ),
    # Shopify
    path(
        "shopify/auth-url/",
        ShopifyAuthURLView.as_view(),
        name="shopify-auth-url",
    ),
    path(
        "shopify/callback/",
        ShopifyCallbackView.as_view(),
        name="shopify-callback",
    ),
    path(
        "shopify/webhooks/app-uninstalled/",
        ShopifyAppUninstalledWebhookView.as_view(),
        name="shopify-app-uninstalled-webhook",
    ),
    path(
        "shopify/billing-update/",
        ShopifyBillingUpdateView.as_view(),
        name="shopify-billing-update",
    ),
    # Mandatory GDPR compliance webhooks (required for Custom/unlisted + Public
    # distribution). Configure these URLs in the Dev Dashboard app settings.
    path(
        "shopify/webhooks/customers-data-request/",
        ShopifyCustomerDataRequestWebhookView.as_view(),
        name="shopify-customers-data-request",
    ),
    path(
        "shopify/webhooks/customers-redact/",
        ShopifyCustomerRedactWebhookView.as_view(),
        name="shopify-customers-redact",
    ),
    path(
        "shopify/webhooks/shop-redact/",
        ShopifyShopRedactWebhookView.as_view(),
        name="shopify-shop-redact",
    ),
    path("sentry/webhook/", SentryWebhookView.as_view(), name="sentry-webhook"),
    path(
        "shopify/connect/",
        ShopifyConnectView.as_view(),
        name="shopify-connect",
    ),
    path(
        "shopify/disconnect/",
        ShopifyDisconnectView.as_view(),
        name="shopify-disconnect",
    ),
    path(
        "shopify/sync/",
        ShopifySyncView.as_view(),
        name="shopify-sync",
    ),
    path(
        "shopify/data/",
        ShopifyDataView.as_view(),
        name="shopify-data",
    ),
    path(
        "shopify/link-app/",
        ShopifyLinkAppView.as_view(),
        name="shopify-link-app",
    ),
    path(
        "wordpress/connect/",
        WordPressConnectView.as_view(),
        name="wordpress-connect",
    ),
    path(
        "wordpress/callback/",
        WordPressCallbackView.as_view(),
        name="wordpress-callback",
    ),
    path(
        "wordpress/disconnect/",
        WordPressDisconnectView.as_view(),
        name="wordpress-disconnect",
    ),
    path(
        "wordpress/sync/",
        WordPressSyncView.as_view(),
        name="wordpress-sync",
    ),
    path(
        "wordpress/data/",
        WordPressDataView.as_view(),
        name="wordpress-data",
    ),
    # WooCommerce
    path("woocommerce/connect/", WooCommerceConnectView.as_view(), name="woocommerce-connect"),
    path("woocommerce/disconnect/", WooCommerceDisconnectView.as_view(), name="woocommerce-disconnect"),
    path("woocommerce/sync/", WooCommerceSyncView.as_view(), name="woocommerce-sync"),
    path("woocommerce/data/", WooCommerceDataView.as_view(), name="woocommerce-data"),
    # Status
    path("status/", IntegrationStatusView.as_view(), name="status"),
    # Slack — report delivery. Connect, choose a channel, disconnect.
    path("slack/auth-url/", SlackAuthURLView.as_view(), name="slack-auth-url"),
    path("slack/callback/", SlackCallbackView.as_view(), name="slack-callback"),
    path("slack/channels/", SlackChannelsView.as_view(), name="slack-channels"),
    path("slack/select-channel/", SlackSelectChannelView.as_view(), name="slack-select-channel"),
    path("slack/disconnect/", SlackDisconnectView.as_view(), name="slack-disconnect"),
]
