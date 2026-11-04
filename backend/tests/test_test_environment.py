import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.services import connection


def test_rate_reset_refuses_non_test_environment(settings):
    store = connection()
    key = "rate:treffuno:test:environment-guard-probe"
    store.set(key, "3", ex=60)
    settings.APP_ENV = "development"
    try:
        with pytest.raises(CommandError, match="Only treffuno-test"):
            call_command("clear_test_limits")
        assert store.get(key) == b"3"
    finally:
        store.delete(key)
