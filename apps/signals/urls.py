from django.urls import path

from .collect.views import CollectView, ScriptView, TrackerSettingsView
from .views import ActionLedgerView

urlpatterns = [
    path("runs/s/<str:slug>/actions/", ActionLedgerView.as_view(), name="signals-actions"),
    path("runs/s/<str:slug>/tracker/", TrackerSettingsView.as_view(), name="signals-tracker"),
    path("collect/", CollectView.as_view(), name="signals-collect"),
    path("s.js", ScriptView.as_view(), name="signals-script"),
]
