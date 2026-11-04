import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def build_application():
    from django.core.asgi import get_asgi_application

    http = get_asgi_application()
    from channels.auth import AuthMiddlewareStack
    from channels.routing import ProtocolTypeRouter, URLRouter
    from channels.security.websocket import OriginValidator
    from django.conf import settings
    from django.urls import path

    from realtime.consumer import Updates

    return ProtocolTypeRouter(
        {
            "http": http,
            "websocket": OriginValidator(
                AuthMiddlewareStack(URLRouter([path("ws/v1/updates", Updates.as_asgi())])),
                [settings.PUBLIC_ORIGIN],
            ),
        }
    )


application = build_application()
