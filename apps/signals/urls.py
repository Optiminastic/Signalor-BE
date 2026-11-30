from django.urls import path

from .collect.views import CollectView, ScriptView, ServerCollectView, TrackerSettingsView
from .mentions.views import AiMentionsMarketView, AiMentionsRefreshView, AiMentionsView
from .pickup.views import PickupForecastView
from .products.google.views import GoogleShoppingStartView
from .products.views import ProductAuditStartView, ProductAuditView
from .reviews.views import ReviewsRefreshView, ReviewsView
from .views import ActionLedgerView, ActionWindowsView, SalesView

urlpatterns = [
    path("runs/s/<str:slug>/actions/", ActionLedgerView.as_view(), name="signals-actions"),
    path(
        "runs/s/<str:slug>/actions/<str:action_id>/windows/",
        ActionWindowsView.as_view(),
        name="signals-action-windows",
    ),
    path("runs/s/<str:slug>/sales/", SalesView.as_view(), name="signals-sales"),
    path("runs/s/<str:slug>/products/", ProductAuditView.as_view(), name="signals-products"),
    path("runs/s/<str:slug>/pickup/", PickupForecastView.as_view(), name="signals-pickup"),
    path("runs/s/<str:slug>/reviews/", ReviewsView.as_view(), name="signals-reviews"),
    path("runs/s/<str:slug>/reviews/refresh/", ReviewsRefreshView.as_view(), name="signals-reviews-refresh"),
    path("runs/s/<str:slug>/ai-mentions/", AiMentionsView.as_view(), name="signals-ai-mentions"),
    path(
        "runs/s/<str:slug>/ai-mentions/refresh/",
        AiMentionsRefreshView.as_view(),
        name="signals-ai-mentions-refresh",
    ),
    path(
        "runs/s/<str:slug>/ai-mentions/market/",
        AiMentionsMarketView.as_view(),
        name="signals-ai-mentions-market",
    ),
    path("runs/s/<str:slug>/products/audit/", ProductAuditStartView.as_view(), name="signals-products-audit"),
    path(
        "runs/s/<str:slug>/products/google-shopping/",
        GoogleShoppingStartView.as_view(),
        name="signals-products-google-shopping",
    ),
    path("runs/s/<str:slug>/tracker/", TrackerSettingsView.as_view(), name="signals-tracker"),
    path("collect/", CollectView.as_view(), name="signals-collect"),
    path("server/collect/", ServerCollectView.as_view(), name="signals-server-collect"),
    path("s.js", ScriptView.as_view(), name="signals-script"),
]
