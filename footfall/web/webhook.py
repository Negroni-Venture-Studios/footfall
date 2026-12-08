"""GitHub's webhook, as the web process takes it.

The web process holds no GitHub secret. It checks the shape of the headers and the size of
the body, then passes the delivery to the orchestrator, which checks the signature and acts.
Nothing here logs a delivery, and nothing it raises carries a signature or a body.

Django's ASGI handler has read the whole request body before the view runs, so the view's own
read limits what it passes on, not what arrives. Caddy's cap of 1 MB bounds what arrives. The
view passes on at most 40 KiB.
"""

import asyncio

from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from footfall.orchestrator.client import OrchestratorError, OrchestratorRefused
from footfall.web import orchestrator
from footfall.webhook import BODY_MOST, DELIVERY, EVENT, SIGNATURE

ORCHESTRATOR_WAIT = 5.0  # seconds, read when used

NOT_SIGNED = "The signature does not match.\n"
TOO_LARGE = "The body is larger than 40 KiB. Footfall's hourly check will catch up.\n"
REFUSED = "Footfall's orchestrator could not take the delivery. Its hourly check will catch up.\n"
NO_ANSWER = "Footfall's orchestrator did not answer. Its hourly check will catch up.\n"


def _plain(status: int, text: str) -> HttpResponse:
    response = HttpResponse(text, status=status, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response


@csrf_exempt
@require_http_methods(["POST"])
async def receive(request: HttpRequest) -> HttpResponse:
    event = request.headers.get("X-GitHub-Event", "")
    delivery = request.headers.get("X-GitHub-Delivery", "")
    if not (EVENT.fullmatch(event) and DELIVERY.fullmatch(delivery)):
        return _plain(400, "A delivery needs the X-GitHub-Event and X-GitHub-Delivery headers.\n")
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not SIGNATURE.fullmatch(signature):
        return _plain(401, NOT_SIGNED)
    length = request.headers.get("Content-Length", "")
    if length.isascii() and length.isdigit() and int(length) > BODY_MOST:
        return _plain(413, TOO_LARGE)
    body = request.read(BODY_MOST + 1)
    if len(body) > BODY_MOST:
        return _plain(413, TOO_LARGE)
    try:
        async with asyncio.timeout(ORCHESTRATOR_WAIT):
            taken = await orchestrator.connect().deliver(event, delivery, signature, body)
    except OrchestratorRefused:
        return _plain(503, REFUSED)
    except (OrchestratorError, TimeoutError):
        return _plain(503, NO_ANSWER)
    if not taken:
        return _plain(401, NOT_SIGNED)
    return _plain(202, "Taken.\n")
