#backend/config/urls.py
from django.contrib import admin
from django.urls import include, path
from django.views.decorators.cache import never_cache
from django.http import JsonResponse


@never_cache
def health_check(_request):
    return JsonResponse({"status": "ok", "service": "hawan-karao-api"})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/health/", health_check, name="health-check"),
    path("api/v1/auth/", include("user_accounts.urls")),
    path("api/v1/pandits/", include("pandit_registration.urls")),
    path("api/v1/", include("booking_management.urls")),
]
