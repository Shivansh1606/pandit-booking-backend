#backend/pandit_registration/urls.py
from django.urls import path

from .views import (
    MyPanditProfileView,
    MyPanditDocumentDetailView,
    MyPanditDocumentListCreateView,
    PanditDocumentDownloadView,
    PanditRegistrationView,
    PublicPanditDetailView,
    PublicPanditListView,
)


app_name = "pandits"

urlpatterns = [
    path("", PublicPanditListView.as_view(), name="list"),
    path("register/", PanditRegistrationView.as_view(), name="register"),
    path("me/", MyPanditProfileView.as_view(), name="me"),
    path("documents/", MyPanditDocumentListCreateView.as_view(), name="document-list"),
    path("documents/<uuid:pk>/", MyPanditDocumentDetailView.as_view(), name="document-detail"),
    path("documents/<uuid:pk>/download/", PanditDocumentDownloadView.as_view(), name="document-download"),
    path("<uuid:pk>/", PublicPanditDetailView.as_view(), name="detail"),
]
