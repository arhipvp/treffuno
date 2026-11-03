from drf_spectacular.openapi import AutoSchema


class AccountSchema(AutoSchema):
    def get_override_parameters(self):
        from drf_spectacular.utils import OpenApiParameter

        parameters = list(super().get_override_parameters())
        if self.method not in {"GET", "HEAD", "OPTIONS"}:
            parameters.append(
                OpenApiParameter(
                    "X-CSRFToken",
                    str,
                    OpenApiParameter.HEADER,
                    required=True,
                    description="Same-origin CSRF token obtained from GET /api/v1/auth/csrf.",
                )
            )
        return parameters
