from django.urls import path

from .views import explorer_page, explorer_routes

urlpatterns = [
    path("", explorer_page, name="api-explorer"),
    path("routes/", explorer_routes, name="api-explorer-routes"),
]
