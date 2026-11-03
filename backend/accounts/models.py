import secrets
import uuid
from datetime import timedelta

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.utils import timezone as django_timezone

from .crypto import blind, decrypt, encrypt, normalize_email, token_digest, token_value


class AccountManager(BaseUserManager):
    def create_user(self, email, password=None, **extra):
        account = self.model(**extra)
        account.set_email(email)
        account.set_password(password)
        account.save(using=self._db)
        return account


class Account(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email_ciphertext = models.TextField()
    email_key = models.CharField(max_length=64, unique=True)
    email_verified_at = models.DateTimeField(null=True)
    nickname = models.CharField(max_length=30, unique=True)
    display_name = models.CharField(max_length=80)
    locale = models.CharField(max_length=2, default="de", choices=[("de", "de"), ("en", "en")])
    timezone = models.CharField(max_length=80, default="Europe/Berlin")
    discoverable = models.BooleanField(default=True)
    adult_confirmed_at = models.DateTimeField(default=django_timezone.now)
    nickname_changed_at = models.DateTimeField(null=True)
    revision = models.PositiveBigIntegerField(default=1)
    state = models.CharField(max_length=20, default="active")
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    USERNAME_FIELD = "email_key"
    objects = AccountManager()

    @property
    def email(self):
        return decrypt(self.email_ciphertext)

    def set_email(self, email):
        value = normalize_email(email)
        self.email_ciphertext = encrypt(value)
        self.email_key = blind(value)


class NicknameReservation(models.Model):
    nickname = models.CharField(max_length=30, primary_key=True)
    account = models.ForeignKey(Account, on_delete=models.CASCADE)
    expires_at = models.DateTimeField()


class AuthToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(Account, on_delete=models.CASCADE)
    purpose = models.CharField(max_length=20)
    nonce = models.CharField(max_length=64, default=secrets.token_hex)
    digest = models.CharField(max_length=64, unique=True)
    email_ciphertext = models.TextField(blank=True)
    email_key = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @classmethod
    def issue(cls, account, purpose, minutes, email=None):
        token = cls(
            account=account, purpose=purpose, expires_at=django_timezone.now() + timedelta(minutes=minutes)
        )
        if email:
            value = normalize_email(email)
            token.email_ciphertext, token.email_key = encrypt(value), blind(value)
        token.digest = token_digest(token_value(token))
        token.save()
        return token


class LoginSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(Account, on_delete=models.CASCADE)
    session_key = models.CharField(max_length=40, unique=True)
    issued_at = models.DateTimeField(default=django_timezone.now)
    last_seen_at = models.DateTimeField(default=django_timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True)


class EmailDelivery(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token = models.OneToOneField(AuthToken, on_delete=models.CASCADE)
    locale = models.CharField(max_length=2, default="de")
    state = models.CharField(max_length=16, default="pending")
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=django_timezone.now)
    lease_until = models.DateTimeField(null=True)
    sent_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class RequestReplay(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE)
    operation = models.CharField(max_length=80)
    key = models.UUIDField()
    request_digest = models.CharField(max_length=64)
    response_ciphertext = models.TextField()
    status = models.PositiveSmallIntegerField()
    operation_id = models.UUIDField(default=uuid.uuid4)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["account", "operation", "key"], name="unique_account_replay")
        ]


class AccountAudit(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE)
    action = models.CharField(max_length=80)
    reference = models.UUIDField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
