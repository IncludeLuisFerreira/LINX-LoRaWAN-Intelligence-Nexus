from collections.abc import Callable, Sequence
from typing import Any

from fastapi.routing import iter_route_contexts
from slowapi import Limiter
from slowapi.middleware import (
    SlowAPIMiddleware,
    _should_exempt,
    sync_check_limits,
)
from slowapi.util import get_remote_address
from starlette.middleware.base import (
    RequestResponseEndpoint,
)
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import BaseRoute, get_route_path
from starlette.types import Scope

from identity_api.config import settings

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[settings.rate_limit_default],
    storage_uri=settings.rate_limit_storage_uri,
    headers_enabled=True,
    swallow_errors=True,
    key_prefix="identity_api",
)


def _find_route_handler(
    routes: Sequence[BaseRoute], scope: Scope
) -> Callable[..., Any] | None:
    """Resolve o endpoint considerando routers aninhados do FastAPI.

    O `SlowAPIMiddleware` do slowapi 0.1.10 procura o endpoint apenas entre
    as rotas de primeiro nível de `app.routes`. No FastAPI 0.141 routers
    incluídos viram `_IncludedRouter`, que não expõe `endpoint`; sem esta
    resolução o middleware considera toda rota incluída isenta e o limite
    global nunca é aplicado.
    """
    handler = None
    request_path = get_route_path(scope)
    for route_context in iter_route_contexts(routes):
        path_regex = getattr(route_context, "path_regex", None)
        if path_regex is None or path_regex.match(request_path) is None:
            continue
        methods = getattr(route_context, "methods", None)
        if methods and scope.get("method") not in methods:
            continue
        handler = route_context.endpoint
    return handler


class IdentityRateLimitMiddleware(SlowAPIMiddleware):
    """`SlowAPIMiddleware` com busca de endpoint compatível com o FastAPI."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        app = request.app
        current_limiter: Limiter = app.state.limiter

        if not current_limiter.enabled:
            return await call_next(request)

        handler = _find_route_handler(app.routes, request.scope)
        if _should_exempt(current_limiter, handler):
            return await call_next(request)

        error_response, should_inject_headers = sync_check_limits(
            current_limiter, request, handler, app
        )
        if error_response is not None:
            return error_response

        response = await call_next(request)
        if should_inject_headers:
            response = current_limiter._inject_headers(
                response, request.state.view_rate_limit
            )
        return response
