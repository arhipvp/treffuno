from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend


class EmailBackend(SMTPBackend):
    def send_messages(self, email_messages):
        messages = list(email_messages or [])
        if settings.CLOSED_ACCEPTANCE:
            allowed = settings.CLOSED_REGISTRATION_ADDRESSES
            if any(
                recipient.casefold() not in allowed
                for message in messages
                for recipient in message.recipients()
            ):
                raise ValueError("CLOSED_RECIPIENT_NOT_ALLOWED")
        return super().send_messages(messages)
