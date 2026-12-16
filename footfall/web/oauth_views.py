"""The OAuth server's token and revocation endpoints, and its two metadata documents.

The token and revocation views are the library's, set to serve only the code and refresh
grants and to refuse a resource that is not Footfall's endpoint. The documents are Footfall's
own, so they say exactly what is served. Nothing here logs a token, a code, or a verifier.
"""

from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods
from oauth2_provider.views import RevokeTokenView as LibraryRevokeView
from oauth2_provider.views import TokenView as LibraryTokenView
from oauthlib.oauth2 import WebApplicationServer

from footfall.web import oauth

__all__ = ["RevokeView", "TokenView", "authorization_server", "protected_resource"]

_ONLY_THE_ENDPOINT = "Footfall issues tokens for its MCP endpoint alone."


def _json(data: dict[str, Any], status: int = 200) -> JsonResponse:
    response = JsonResponse(data, status=status)
    response["Cache-Control"] = "no-store"
    return response


class TokenView(LibraryTokenView):
    """The token endpoint, for the authorisation code grant and the refresh token grant alone.
    A grant of any other kind, the device flow's included, is the server's to refuse as one it
    does not serve."""

    server_class = WebApplicationServer
    validator_class = oauth.Validator

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if any(one != oauth.resource() for one in request.POST.getlist("resource")):
            return _json({"error": "invalid_target", "error_description": _ONLY_THE_ENDPOINT}, 400)
        response: HttpResponse = self.authorization_flow_token_response(request)
        response["Cache-Control"] = "no-store"
        return response


class RevokeView(LibraryRevokeView):
    server_class = WebApplicationServer
    validator_class = oauth.Validator


@require_http_methods(["GET"])
def authorization_server(request: HttpRequest) -> HttpResponse:
    """RFC 8414: what this server offers a client."""
    base = oauth.issuer()
    return _json(
        {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": list(oauth.SCOPES),
            "authorization_response_iss_parameter_supported": True,
            "client_id_metadata_document_supported": True,
            "registration_endpoint": f"{base}/oauth/register",
        }
    )


@require_http_methods(["GET"])
def protected_resource(request: HttpRequest) -> HttpResponse:
    """RFC 9728: the MCP endpoint, and the server that issues tokens for it."""
    return _json(
        {
            "resource": oauth.resource(),
            "authorization_servers": [oauth.issuer()],
            "scopes_supported": list(oauth.SCOPES),
            "bearer_methods_supported": ["header"],
            "resource_name": "Footfall",
        }
    )
