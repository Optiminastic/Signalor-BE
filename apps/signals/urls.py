from django.urls import path

from .views import ActionLedgerView

urlpatterns = [
    path("runs/s/<str:slug>/actions/", ActionLedgerView.as_view(), name="signals-actions"),
]
