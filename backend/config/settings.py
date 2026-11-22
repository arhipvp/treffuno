import base64
import hashlib
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_ENV = os.getenv("APP_ENV", "development")
if APP_ENV not in {"development", "test", "production"}:
    raise RuntimeError("Unknown environment")
LOCAL = APP_ENV in {"development", "test"}
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "synthetic-local-only-treffuno-never-use-in-production-2026")
if not LOCAL and ("synthetic" in SECRET_KEY or len(SECRET_KEY) < 50):
    raise RuntimeError("Production requires a separate secret")
DEBUG = False
ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,backend,testserver").split(",")
PUBLIC_ORIGIN = os.getenv("PUBLIC_ORIGIN", "http://localhost:8090").rstrip("/")
if not LOCAL and not PUBLIC_ORIGIN.startswith("https://"):
    raise RuntimeError("Production requires HTTPS")
CSRF_TRUSTED_ORIGINS = [PUBLIC_ORIGIN]
CSRF_FAILURE_VIEW = "accounts.http.csrf_failure"
ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "drf_spectacular",
    "accounts",
    "events",
    "preparation",
    "discussions",
    "finances",
    "materials",
    "notifications",
    "data_rights",
    "measurement",
    "realtime",
]
MIDDLEWARE = [
    "accounts.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.SessionLifetimeMiddleware",
]
AUTH_USER_MODEL = "accounts.Account"
AUTHENTICATION_BACKENDS = ["accounts.auth.EmailBackend"]
COOKIE_PREFIX = "treffuno_test" if APP_ENV == "test" else "treffuno"
SESSION_COOKIE_NAME = COOKIE_PREFIX + "_session"
CSRF_COOKIE_NAME = "treffuno_test_csrf" if APP_ENV == "test" else "csrftoken"
SIGNUP_COOKIE_NAME = COOKIE_PREFIX + "_signup"
GUEST_COOKIE_NAME = COOKIE_PREFIX + "_guest"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not LOCAL
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 30 * 86400
CSRF_COOKIE_SECURE = not LOCAL
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_SSL_REDIRECT = not LOCAL
SECURE_HSTS_SECONDS = 0 if LOCAL else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not LOCAL
SECURE_HSTS_PRELOAD = False
SECURE_REFERRER_POLICY = "no-referrer"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
        "OPTIONS": {"user_attributes": ["nickname", "display_name", "email"]},
    },
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("POSTGRES_DB", "treffuno"),
        "USER": os.getenv("POSTGRES_USER", "local"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", "local"),
        "HOST": os.getenv("POSTGRES_HOST", "db"),
        "PORT": os.getenv("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 0,
    }
}
VALKEY_URL = os.getenv("VALKEY_URL", "redis://valkey:6379/0")
CELERY_BROKER_URL = VALKEY_URL
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://valkey:6379/1")
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_RESULT_SERIALIZER = "json"
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ROUTES = {
    "realtime.tasks.publish_pending": {"queue": "realtime"},
    "materials.tasks.process_media": {"queue": "media"},
    "notifications.tasks.*": {"queue": "notifications"},
}
CELERY_BEAT_SCHEDULE = {
    "measurement": {"task": "measurement.tasks.maintain", "schedule": 30.0},
    "data-rights": {"task": "data_rights.tasks.maintain", "schedule": 10.0},
    "realtime-recovery": {"task": "realtime.tasks.publish_pending", "schedule": 5.0},
    "media-recovery": {"task": "materials.tasks.process_media", "schedule": 10.0},
    "notification-delivery": {"task": "notifications.tasks.deliver", "schedule": 5.0},
    "notification-schedule": {"task": "notifications.tasks.schedule", "schedule": 60.0},
    "notification-cleanup": {"task": "notifications.tasks.cleanup", "schedule": 3600.0},
    "event-maintenance": {"task": "events.tasks.maintain_events", "schedule": 60.0},
    "deliver-auth-mail": {"task": "accounts.tasks.deliver_pending", "schedule": 5.0},
    "cleanup-auth": {"task": "accounts.tasks.cleanup_auth", "schedule": 3600.0},
}
CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels_redis.core.RedisChannelLayer", "CONFIG": {"hosts": [VALKEY_URL]}}
}
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = "mailpit" if LOCAL else os.getenv("SMTP_HOST", "")
EMAIL_PORT = 1025 if LOCAL else int(os.getenv("SMTP_PORT", "587"))
SMTP_SECURITY = os.getenv("SMTP_SECURITY", "starttls")
if not LOCAL and SMTP_SECURITY not in {"starttls", "tls"}:
    raise RuntimeError("Production SMTP requires TLS")
EMAIL_USE_TLS = not LOCAL and SMTP_SECURITY == "starttls"
EMAIL_USE_SSL = not LOCAL and SMTP_SECURITY == "tls"
EMAIL_TIMEOUT = 8
DEFAULT_FROM_EMAIL = os.getenv("SMTP_FROM", "Treffuno <notifications@treffuno.invalid>")
EMAIL_HOST_USER = "" if LOCAL else os.getenv("SMTP_USER", "")
EMAIL_HOST_PASSWORD = "" if LOCAL else os.getenv("SMTP_PASSWORD", "")
EXTERNAL_MAIL_ENABLED = not LOCAL and os.getenv("EXTERNAL_MAIL_ENABLED") == "1"
REGISTRATION_ENABLED = LOCAL or os.getenv("REGISTRATION_ENABLED") == "1"
CLOSED_ACCEPTANCE = not LOCAL and os.getenv("CLOSED_ACCEPTANCE") == "1"
CLOSED_REGISTRATION_ADDRESSES = {
    value.strip().casefold()
    for value in os.getenv("CLOSED_REGISTRATION_ADDRESSES", "").split(",")
    if CLOSED_ACCEPTANCE and value.strip()
}
if EXTERNAL_MAIL_ENABLED and (
    not all((EMAIL_HOST, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD)) or ".invalid>" in DEFAULT_FROM_EMAIL
):
    raise RuntimeError("Production mail needs an authenticated SMTP relay and verified sender")
if not LOCAL and REGISTRATION_ENABLED and not EXTERNAL_MAIL_ENABLED:
    raise RuntimeError("Production registration requires working email configuration")
ANALYTICS_ENABLED = os.getenv("ANALYTICS_ENABLED") == "1"
ANALYTICS_SYNTHETIC = LOCAL or os.getenv("ANALYTICS_SYNTHETIC") == "1"
ANALYTICS_ENDPOINT = os.getenv("ANALYTICS_ENDPOINT", "").rstrip("/")
ANALYTICS_INGEST_KEY = os.getenv("ANALYTICS_INGEST_KEY", "")
if not LOCAL and ANALYTICS_ENABLED and not all((ANALYTICS_ENDPOINT, ANALYTICS_INGEST_KEY)):
    raise RuntimeError("Production measurements require a private receiver and separate ingest credential")
EXPORT_ROOT = os.getenv("EXPORT_ROOT", "/media/private/exports")
PRIVATE_STORAGE_ROOT = os.getenv("PRIVATE_STORAGE_ROOT", "/media/private")
MEDIA_SCANNER_HOST = os.getenv("MEDIA_SCANNER_HOST", "scanner")
MEDIA_EVENT_LIMIT = int(os.getenv("MEDIA_EVENT_LIMIT", str(1024**3)))
MEDIA_ACCOUNT_LIMIT = int(os.getenv("MEDIA_ACCOUNT_LIMIT", str(250 * 1024**2)))
MEDIA_TOTAL_LIMIT = int(os.getenv("MEDIA_TOTAL_LIMIT", str(10 * 1024**3)))
OUTBOUND_GUEST_INVITATIONS_ENABLED = False
THIRD_PARTY_EMAIL_STORAGE_ENABLED = False
PUBLIC_EVENTS_ENABLED = False
SERIES_ENABLED = False


def key(name):
    value = os.getenv(name)
    if value:
        return value
    if not LOCAL:
        raise RuntimeError(f"{name} is required")
    return base64.urlsafe_b64encode(hashlib.sha256(("synthetic-local-" + name).encode()).digest()).decode()


DATA_ENCRYPTION_KEY = key("DATA_ENCRYPTION_KEY")
EMAIL_INDEX_KEY = key("EMAIL_INDEX_KEY")
TOKEN_DERIVATION_KEY = key("TOKEN_DERIVATION_KEY")
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_SCHEMA_CLASS": "accounts.schema.AccountSchema",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "accounts.http.exception_handler",
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
}
SPECTACULAR_SETTINGS = {
    "TITLE": "Treffuno API",
    "VERSION": "0.7.0",
    "DESCRIPTION": (
        "Implemented S01 accounts, S02 event access, S03 preparation, S04 discussions, "
        "S05 finances, S06 private media, S07 notifications, data rights and opt-in measurement. "
        "Later stages remain planned."
    ),
    "OAS_VERSION": "3.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "DstFoldEnum": [(0, 0), (1, 1)],
        "EventRoleEnum": ["coorganizer", "participant"],
        "TaskStateEnum": ["open", "in_progress", "done", "cancelled"],
        "ChannelStateEnum": ["open", "archived"],
        "ChannelKindEnum": ["general", "topic"],
        "PollKindEnum": ["date", "location", "custom"],
        "SharePolicyEnum": ["confirm", "immediate"],
        "CostStateEnum": ["planned", "paid", "voided"],
        "ExpenseShareStateEnum": ["pending", "approved", "disputed"],
        "TransferStateEnum": [
            "draft",
            "pending",
            "confirmed",
            "rejected",
            "cancelled",
            "voided_by_correction",
        ],
        "TransferCorrectionStateEnum": ["pending", "confirmed", "rejected"],
    },
}
LANGUAGE_CODE = "de"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_MEMORY_SIZE = 262144
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"django.request": {"handlers": ["console"], "level": "CRITICAL", "propagate": False}},
}
