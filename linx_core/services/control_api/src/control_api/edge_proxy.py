"""Proxy HTTP comum do control_api para o telemetry_edge do tenant."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import HTTPException, status
from linx_shared.security.secrets import derive_app_service_token
from pydantic import ValidationError

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
APP_ID_HEADER = "X-Linx-App-Id"
WEBHOOKS_PATH = "/internal/v1/webhooks"


def edge_headers(
    app_id: uuid.UUID, app_service_token_pepper: str
) -> dict[str, str]:
    token = derive_app_service_token(
        str(app_id), (app_service_token_pepper or "").strip()
    )
    return {
        EDGE_SERVICE_TOKEN_HEADER: token,
        APP_ID_HEADER: str(app_id),
    }


def response_detail(response: httpx.Response, fallback: str) -> str:
    try:
        body = response.json()
    except ValueError:
        return fallback
    if isinstance(body, dict) and isinstance(body.get("detail"), str):
        return body["detail"]
    return fallback


def proxy_request(
    method: str,
    url: str,
    *,
    app_id: uuid.UUID,
    app_service_token_pepper: str,
    client_factory: Callable[[], httpx.Client],
    expected_status: int,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    not_found_detail: str = "Webhook not found!",
) -> httpx.Response:
    try:
        with client_factory() as client:
            response = client.request(
                method,
                url,
                json=json,
                params=params,
                headers=edge_headers(app_id, app_service_token_pepper),
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge unavailable",
        ) from exc

    if response.status_code == expected_status:
        return response
    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=response_detail(response, not_found_detail),
        )
    if response.status_code in (
        status.HTTP_400_BAD_REQUEST,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ):
        raise HTTPException(
            status_code=response.status_code,
            detail=response_detail(response, "Invalid webhook request"),
        )
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Telemetry edge error",
    )


def json_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge invalid response",
        ) from exc


def validate(model: Any, data: Any) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge invalid response",
        ) from exc


def validate_list(model: Any, data: Any) -> list[Any]:
    if not isinstance(data, list):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge invalid response",
        )
    return [validate(model, item) for item in data]
