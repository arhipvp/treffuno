import base64
import hashlib
import hmac
import unicodedata

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email


def normalize_email(value):
    value = unicodedata.normalize("NFC", value.strip())
    try:
        local, domain = value.rsplit("@", 1)
        domain = domain.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError) as exc:
        raise ValidationError("Invalid email", code="invalid") from exc
    if not local.isascii() or len(value) > 254:
        raise ValidationError("Invalid email", code="invalid")
    value = local + "@" + domain
    if len(value) > 254:
        raise ValidationError("Invalid email", code="invalid")
    validate_email(value)
    return value


def blind(value):
    return hmac.new(settings.EMAIL_INDEX_KEY.encode(), value.casefold().encode(), hashlib.sha256).hexdigest()


def encrypt(value):
    return Fernet(settings.DATA_ENCRYPTION_KEY.encode()).encrypt(value.encode()).decode()


def decrypt(value):
    return Fernet(settings.DATA_ENCRYPTION_KEY.encode()).decrypt(value.encode()).decode()


def token_value(token):
    payload = f"{token.id}:{token.nonce}:{token.purpose}".encode()
    value = hmac.new(settings.TOKEN_DERIVATION_KEY.encode(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def token_digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()
