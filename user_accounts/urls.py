#backend/user_accounts/urls.py
from django.urls import path

from .views import CurrentUserView, LoginView, LogoutView, OtpRequestView, PasswordChangeView, PasswordResetRequestView, PasswordResetView, RefreshTokenView, SignUpView


app_name = "accounts"

urlpatterns = [
    path("otp/request/", OtpRequestView.as_view(), name="otp-request"),
    path("signup/", SignUpView.as_view(), name="signup"),
    path("login/", LoginView.as_view(), name="login"),
    path("token/refresh/", RefreshTokenView.as_view(), name="token-refresh"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("me/", CurrentUserView.as_view(), name="me"),
    path("password/", PasswordChangeView.as_view(), name="password-change"),
    path("password/reset/request/", PasswordResetRequestView.as_view(), name="password-reset-request"),
    path("password/reset/", PasswordResetView.as_view(), name="password-reset"),
]
