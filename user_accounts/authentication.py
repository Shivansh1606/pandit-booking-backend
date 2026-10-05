#backend/user_accounts/authentication.py
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from .validators import normalize_mobile_number


class MobileOrLegacyEmailBackend(ModelBackend):
    """Mobile-first authentication with email fallback for pre-migration admin users."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        UserModel = get_user_model()
        credential = kwargs.get(UserModel.USERNAME_FIELD) or username
        if not credential or password is None:
            return None

        try:
            if "@" in str(credential):
                user = UserModel.objects.get(email__iexact=str(credential).strip())
            else:
                user = UserModel.objects.get(phone=normalize_mobile_number(credential))
        except (UserModel.DoesNotExist, ValidationError):
            UserModel().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
