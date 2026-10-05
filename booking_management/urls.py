from django.urls import path
from . import views
from .dashboards import CustomerDashboard, PanditDashboard

urlpatterns = [
    path("dashboards/customer/", CustomerDashboard.as_view()),
    path("dashboards/pandit/", PanditDashboard.as_view()),
    path("services/", views.ServiceList.as_view()),
    path("services/<slug:slug>/", views.ServiceDetail.as_view()),
    path("offerings/", views.OfferingList.as_view()),
    path("availability/<uuid:pandit_id>/", views.PublicAvailability.as_view()),
    path("schedule/", views.MySchedule.as_view()),
    path("schedule/<uuid:window_id>/", views.DeleteWindow.as_view()),
    path("bookings/", views.BookingList.as_view()),
    path("bookings/<uuid:pk>/", views.BookingDetail.as_view(), name="booking-detail"),
    *[path(f"bookings/<uuid:pk>/{command}/", views.BookingAction.as_view(), {"command": command}) for command in ("quote", "accept", "cancel", "decline")],
]
