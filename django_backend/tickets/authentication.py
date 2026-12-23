
import hmac
from functools import wraps

from django.conf import settings
from django.http import JsonResponse


def require_api_token(setting_name):
    """
    Protect an API endpoint using a Bearer token
    stored in Django settings.
    """

    def decorator(view_func):

        @wraps(view_func)
        def wrapped_view(request, *args, **kwargs):

            expected_token = getattr(
                settings,
                setting_name,
                ""
            )

            # Fail closed if the server token is not configured.
            if not isinstance(expected_token, str) or not expected_token.strip() or not expected_token.isascii():
                return JsonResponse(
                    {
                        "status": "error",
                        "message": "API authentication is not configured"
                    },
                    status=503
                )

            authorization = request.headers.get(
                "Authorization", ""
            )

            scheme, separator, supplied_token = (
                authorization.partition(" ")
            )

            if (
                scheme.lower() != "bearer"
                or not separator
                or not supplied_token
                or not supplied_token.isascii()
                or not hmac.compare_digest(
                    supplied_token,
                    expected_token
                )
            ):
                return JsonResponse(
                    {
                        "status": "error",
                        "message": "Unauthorized"
                    },
                    status=401
                )

            return view_func(request, *args, **kwargs)

        return wrapped_view

    return decorator
