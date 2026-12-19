from django.urls import path

from .delete_code_views import OrganizationDeleteCodeView
from .views import (
    BrandProfileReviewView,
    BrandProfileView,
    CheckOrganizationView,
    OnboardView,
    OrganizationDetailView,
    OrganizationListView,
    PlatformBrandsView,
)

app_name = "organizations"

urlpatterns = [
    path("organizations/onboard/", OnboardView.as_view(), name="onboard"),
    path("organizations/check/", CheckOrganizationView.as_view(), name="check"),
    path("organizations/", OrganizationListView.as_view(), name="org-list"),
    path("organizations/platform/", PlatformBrandsView.as_view(), name="platform-brands"),
    path("organizations/<int:pk>/", OrganizationDetailView.as_view(), name="org-detail"),
    path("organizations/<int:pk>/delete-code/", OrganizationDeleteCodeView.as_view(), name="org-delete-code"),
    path(
        "organizations/<slug:slug>/brand-profile/",
        BrandProfileView.as_view(),
        name="brand-profile",
    ),
    path(
        "organizations/<slug:slug>/brand-profile/review/",
        BrandProfileReviewView.as_view(),
        name="brand-profile-review",
    ),
]
