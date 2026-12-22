from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework import authentication, exceptions
from rest_framework_simplejwt.authentication import JWTAuthentication
from soroscan.ingest.models import APIKey


class EmailOrUsernameModelBackend(ModelBackend):
    """
    Allows authentication using either username or email address.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        user_model = get_user_model()
        if username is None:
            username = kwargs.get(user_model.USERNAME_FIELD)
        if not username or not password:
            return None

        try:
            user = user_model.objects.get(
                Q(username__iexact=username) | Q(email__iexact=username)
            )
        except user_model.DoesNotExist:
            return None
        except user_model.MultipleObjectsReturned:
            user = user_model.objects.filter(
                Q(username__iexact=username) | Q(email__iexact=username)
            ).first()

        if user and user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None


def looks_like_jwt(token: str) -> bool:
    """JWTs are three dot-separated segments; SoroScan API keys contain no dots."""
    return token.count(".") == 2


def extract_api_key(authorization_header: str) -> str | None:
    """Return the API key carried by an ``Authorization`` header, if any.

    Accepted forms:

    * ``ApiKey <key>``  (the original scheme)
    * ``Bearer <key>``  (what the official SDKs send), when the value is not a JWT

    Query-string keys are deliberately not accepted: they end up in access logs.
    """
    parts = (authorization_header or "").split(None, 1)
    if len(parts) != 2:
        return None
    scheme, token = parts[0].lower(), parts[1].strip()
    if not token:
        return None
    if scheme == "apikey":
        return token
    if scheme == "bearer" and not looks_like_jwt(token):
        return token
    return None


class BearerJWTAuthentication(JWTAuthentication):
    """JWT authentication that ignores ``Bearer`` values that are not JWTs.

    The stock class rejects any invalid bearer token with 401, which would stop
    a ``Bearer <api-key>`` request from ever reaching ``APIKeyAuthentication``.
    """

    def authenticate(self, request):
        header = self.get_header(request)
        raw_token = self.get_raw_token(header) if header else None
        if raw_token is None or not looks_like_jwt(raw_token.decode("utf-8", "ignore")):
            return None
        return super().authenticate(request)


class APIKeyAuthentication(authentication.BaseAuthentication):
    """
    API key based authentication.

    Pass the key in the ``Authorization`` header, either as

        Authorization: ApiKey 401f7ac837da42b97f613d789819ff93537bee6a
        Authorization: Bearer 401f7ac837da42b97f613d789819ff93537bee6a

    A key that does not exist or is revoked is a ``401``.
    """

    def authenticate(self, request):
        key_str = extract_api_key(request.META.get("HTTP_AUTHORIZATION", ""))
        if not key_str:
            return None

        try:
            api_key = APIKey.objects.select_related("user").get(key=key_str, is_active=True)
        except APIKey.DoesNotExist:
            raise exceptions.AuthenticationFailed("Invalid or inactive API Key")

        # Set the api_key object on the request so throttles can reuse it
        request.api_key = api_key
        return (api_key.user, api_key)

    def authenticate_header(self, request):
        return 'ApiKey realm="api"'


class BearerJWTAuthenticationScheme(OpenApiAuthenticationExtension):
    """Register BearerJWTAuthentication with drf-spectacular as a Bearer/JWT scheme."""
    target_class = "soroscan.authentication.BearerJWTAuthentication"
    name = "jwtAuth"

    def get_security_definition(self, auto_schema):
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }


class APIKeyAuthenticationScheme(OpenApiAuthenticationExtension):
    """Register APIKeyAuthentication with drf-spectacular as an ApiKey scheme."""
    target_class = "soroscan.authentication.APIKeyAuthentication"
    name = "apiKeyAuth"

    def get_security_definition(self, auto_schema):
        return {
            "type": "apiKey",
            "in": "header",
            "name": "Authorization",
            "description": (
                "API key authentication. "
                "Pass the key as ``Authorization: ApiKey <key>`` "
                "or ``Authorization: Bearer <key>``."
            ),
        }
