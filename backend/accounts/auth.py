from django.contrib.auth.backends import BaseBackend
from django.core.exceptions import ValidationError

from .crypto import blind, normalize_email
from .models import Account


class EmailBackend(BaseBackend):
    def authenticate(self, request, email=None, password=None, **kwargs):
        try:
            user = Account.objects.filter(email_key=blind(normalize_email(email or ""))).first()
        except ValidationError:
            user = None
        if user is None:
            Account().set_password(password or "")
            return None
        if user.check_password(password or "") and user.is_active:
            return user
        return None

    def get_user(self, user_id):
        return Account.objects.filter(pk=user_id, is_active=True).first()
