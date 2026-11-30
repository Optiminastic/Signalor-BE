from django.urls import path

from .collect.views import CollectView, ScriptView, ServerCollectView, TrackerSettingsView
from .views import ActionLedgerView, SalesView

urlpatterns = [
    path("runs/s/<str:slug>/actions/", ActionLedgerView.as_view(), name="signals-actions"),
    path("runs/s/<str:slug>/sales/", SalesView.as_view(), name="signals-sales"),
    path("runs/s/<str:slug>/tracker/", TrackerSettingsView.as_view(), name="signals-tracker"),
    path("collect/", CollectView.as_view(), name="signals-collect"),
    path("server/collect/", ServerCollectView.as_view(), name="signals-server-collect"),
    path("s.js", ScriptView.as_view(), name="signals-script"),
]
