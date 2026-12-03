"""Rate limiting global do identity_api.

O `IdentityRateLimitMiddleware` depende de detalhes privados do slowapi
0.1.10 (`_should_exempt`, `sync_check_limits` e `Limiter._inject_headers`)
para contornar os routers aninhados do FastAPI 0.141. Por isso o slowapi é
pinado exatamente em 0.1.10: ao atualizar a biblioteca, revalide os testes
de limite global e de isenção do `/health` e remova o shim se o middleware
upstream voltar a resolver as rotas incluídas sozinho.

O limite global usa `application_limits` (escopo `global`) e não
`default_limits`: o bucket fica compartilhado entre todas as rotas, em vez de
um bucket por URL. O middleware também roda as chamadas síncronas ao storage
em threadpool para não bloquear o event loop quando o Redis demora.
"""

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
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import (
    RequestResponseEndpoint,
)
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import BaseRoute, get_route_path
from starlette.types import Scope

from identity_api.config import settings

# Timeouts curtos para o Redis: uma falha de rede não pode segurar o event
# loop nem a requisição por mais de um segundo por operação. O
# `swallow_errors=True` cobre o erro e a API segue (falha aberta).
_STORAGE_OPTIONS = {
    "socket_connect_timeout": 1.0,
    "socket_timeout": 1.0,
}

limiter = Limiter(
    key_func=get_remote_address,
    application_limits=[settings.rate_limit_default],
    storage_uri=settings.rate_limit_storage_uri,
    # O tipo do slowapi declara dict[str, str], mas o redis-py aceita
    # float e converte o timeout; strings quebrariam settimeout.
    storage_options=_STORAGE_OPTIONS,  # type: ignore[arg-type]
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
        # `view_rate_limit` só é definido após uma checagem bem-sucedida. Com
        # o storage fora do ar e `swallow_errors=True` ele fica ausente;
        # inicializar aqui preserva a falha aberta (sem 500), inclusive para
        # endpoints com `@limiter.limit`, que leem o mesmo estado.
        request.state.view_rate_limit = None

        if not current_limiter.enabled:
            return await call_next(request)

        handler = _find_route_handler(app.routes, request.scope)
        if _should_exempt(current_limiter, handler):
            return await call_next(request)

        error_response, should_inject_headers = await run_in_threadpool(
            sync_check_limits, current_limiter, request, handler, app
        )
        if error_response is not None:
            return error_response

        response = await call_next(request)
        view_rate_limit = getattr(request.state, "view_rate_limit", None)
        if should_inject_headers and view_rate_limit is not None:
            response = await run_in_threadpool(
                current_limiter._inject_headers, response, view_rate_limit
            )
        return response
