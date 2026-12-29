"""Cliente read-only CloudWatch GetMetricData para a visão operacional.

Sem dependência de boto3: assina a chamada Query API com AWS SigV4 usando
stdlib/httpx. Credenciais vêm do ambiente ou do IMDSv2 (instance profile do
nó K3s); a role precisa apenas de ``cloudwatch:GetMetricData``.

As consultas são montadas exclusivamente pelo servidor a partir de:
- ``TenantId`` do path autenticado (validado por ``ensure_tenant_access``);
- ``AppId`` das aplicações pertencentes ao tenant no banco;
- nomes fixos de serviço/métrica do catálogo.

Nenhum ``TenantId``/``AppId``/dimensão vem de query/body do cliente.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

import httpx
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.observability.emf import NAMESPACE

IMDSV2_TOKEN_URL = "http://169.254.169.254/latest/api/token"
IMDSV2_ROLE_URL = (
    "http://169.254.169.254/latest/meta-data/iam/security-credentials/"
)
CLOUDWATCH_API_VERSION = "2010-08-01"
SERVICE_NAME = "monitoring"


@dataclass(frozen=True)
class MetricQuery:
    """Uma consulta fixa de métrica (Service + AppId confiáveis).

    Quando ``expression`` é informada, a consulta usa ``Expression`` (metric
    math/SEARCH) em vez de ``MetricStat``; ``metric_name`` segue preenchido
    apenas como chave lógica do resultado.
    """

    id: str
    metric_name: str
    service: str = ""
    app_id: str = ""
    stat: str = "Sum"
    period: int = 300
    expression: str | None = None


@dataclass(frozen=True)
class MetricPoint:
    timestamp: dt.datetime
    value: float


@dataclass
class MetricResult:
    id: str
    points: list[MetricPoint] = field(default_factory=list)
    status_code: str = "Complete"


class MetricsReader(Protocol):
    def get_metric_data(
        self,
        queries: Sequence[MetricQuery],
        *,
        start: dt.datetime,
        end: dt.datetime,
    ) -> dict[str, MetricResult]:
        """Retorna resultados indexados por ``query.id``."""


@dataclass(frozen=True)
class AwsCredentials:
    access_key_id: str
    secret_access_key: str
    session_token: str = ""
    expiration: dt.datetime | None = None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _sign(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signature_key(
    secret_key: str, date_stamp: str, region: str, service: str
) -> bytes:
    key_date = _sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    key_region = _sign(key_date, region)
    key_service = _sign(key_region, service)
    return _sign(key_service, "aws4_request")


def _canonical_query(params: Sequence[tuple[str, str]]) -> str:
    encoded = sorted(
        (
            urllib.parse.quote(str(key), safe="-_.~"),
            urllib.parse.quote(str(value), safe="-_.~"),
        )
        for key, value in params
    )
    return "&".join(f"{key}={value}" for key, value in encoded)


def sigv4_headers(
    *,
    method: str,
    host: str,
    region: str,
    service: str,
    body: str,
    params: Sequence[tuple[str, str]],
    credentials: AwsCredentials,
    now: dt.datetime | None = None,
) -> dict[str, str]:
    """Assina uma requisição POST (form-encoded) com AWS SigV4."""
    del params  # corpo form-encoded; ver canonical_request abaixo
    reference = (now or dt.datetime.now(dt.timezone.utc)).astimezone(
        dt.timezone.utc
    )
    amz_date = reference.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = reference.strftime("%Y%m%d")
    content_type = "application/x-www-form-urlencoded; charset=utf-8"
    payload_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()

    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{host}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "content-type;host;x-amz-date"
    if credentials.session_token:
        canonical_headers += (
            f"x-amz-security-token:{credentials.session_token}\n"
        )
        signed_headers += ";x-amz-security-token"

    canonical_request = "\n".join(
        [
            method.upper(),
            "/",
            # POST form-encoded: a query string canónica (URL) é vazia; os
            # parâmetros Action/Version/MetricDataQueries vão no body e
            # entram apenas no hash do payload.
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _signature_key(
        credentials.secret_access_key, date_stamp, region, service
    )
    signature = hmac.new(
        signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    headers = {
        "Content-Type": content_type,
        "Host": host,
        "X-Amz-Date": amz_date,
        "Authorization": (
            "AWS4-HMAC-SHA256 "
            f"Credential={credentials.access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if credentials.session_token:
        headers["X-Amz-Security-Token"] = credentials.session_token
    return headers


class AwsCredentialProvider:
    """Resolve credenciais do ambiente ou do IMDSv2 com cache."""

    def __init__(
        self,
        *,
        timeout: float = 2.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._timeout = timeout
        self._client = client
        self._cached: AwsCredentials | None = None
        self._lock = threading.Lock()

    def _http(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=self._timeout)

    def _from_env(self) -> AwsCredentials | None:
        import os

        access_key = os.getenv("AWS_ACCESS_KEY_ID", "").strip()
        secret_key = os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
        if not access_key or not secret_key:
            return None
        return AwsCredentials(
            access_key_id=access_key,
            secret_access_key=secret_key,
            session_token=os.getenv("AWS_SESSION_TOKEN", "").strip(),
        )

    def _from_imds(self) -> AwsCredentials:
        client = self._http()
        try:
            token_response = client.put(
                IMDSV2_TOKEN_URL,
                headers={"X-aws-ec2-metadata-token-ttl-seconds": "21600"},
            )
            token_response.raise_for_status()
            token = token_response.text.strip()
            headers = {"X-aws-ec2-metadata-token": token}
            role_response = client.get(IMDSV2_ROLE_URL, headers=headers)
            role_response.raise_for_status()
            role = role_response.text.strip().splitlines()[0]
            creds_response = client.get(
                f"{IMDSV2_ROLE_URL}{role}", headers=headers
            )
            creds_response.raise_for_status()
            payload = creds_response.json()
            expiration = None
            raw_expiration = payload.get("Expiration")
            if isinstance(raw_expiration, str) and raw_expiration:
                expiration = dt.datetime.fromisoformat(
                    raw_expiration.replace("Z", "+00:00")
                )
            return AwsCredentials(
                access_key_id=str(payload["AccessKeyId"]),
                secret_access_key=str(payload["SecretAccessKey"]),
                session_token=str(payload.get("Token") or ""),
                expiration=expiration,
            )
        except Exception as exc:  # noqa: BLE001
            raise ExternalServiceError(
                service="cloudwatch",
                operation="imds_credentials",
                message=f"credenciais AWS indisponíveis: {exc}",
                original_error=exc,
            ) from exc

    def get(self) -> AwsCredentials:
        with self._lock:
            if self._cached is not None:
                expiration = self._cached.expiration
                if expiration is None:
                    return self._cached
                now = dt.datetime.now(dt.timezone.utc)
                if expiration - now > dt.timedelta(seconds=60):
                    return self._cached
            env_creds = self._from_env()
            self._cached = env_creds or self._from_imds()
            return self._cached


def _build_params(
    queries: Sequence[MetricQuery],
    *,
    start: dt.datetime,
    end: dt.datetime,
) -> list[tuple[str, str]]:
    params: list[tuple[str, str]] = [
        ("Action", "GetMetricData"),
        ("Version", CLOUDWATCH_API_VERSION),
        ("StartTime", start.astimezone(dt.timezone.utc).isoformat()),
        ("EndTime", end.astimezone(dt.timezone.utc).isoformat()),
        ("ScanBy", "TimestampDescending"),
    ]
    for index, query in enumerate(queries, start=1):
        prefix = f"MetricDataQueries.member.{index}"
        params.append((f"{prefix}.Id", query.id))
        if query.expression:
            params.extend(
                [
                    (f"{prefix}.Expression", query.expression),
                    (f"{prefix}.Period", str(query.period)),
                    (f"{prefix}.ReturnData", "true"),
                ]
            )
            continue
        params.extend(
            [
                (
                    f"{prefix}.MetricStat.Metric.Namespace",
                    NAMESPACE,
                ),
                (
                    f"{prefix}.MetricStat.Metric.MetricName",
                    query.metric_name,
                ),
                (f"{prefix}.MetricStat.Period", str(query.period)),
                (f"{prefix}.MetricStat.Stat", query.stat),
                (f"{prefix}.ReturnData", "true"),
            ]
        )
        dimensions = (("Service", query.service), ("AppId", query.app_id))
        for dim_index, (name, value) in enumerate(dimensions, start=1):
            dim_prefix = (
                f"{prefix}.MetricStat.Metric.Dimensions.member.{dim_index}"
            )
            params.extend(
                [
                    (f"{dim_prefix}.Name", name),
                    (f"{dim_prefix}.Value", value),
                ]
            )
    return params


def _parse_timestamp(value: str) -> dt.datetime:
    cleaned = (value or "").strip()
    try:
        numeric = float(cleaned)
    except ValueError:
        parsed = dt.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    return dt.datetime.fromtimestamp(numeric, tz=dt.timezone.utc)


def parse_get_metric_data_xml(
    body: str,
) -> dict[str, MetricResult]:
    """Interpreta a resposta XML Query API do CloudWatch."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ExternalServiceError(
            service="cloudwatch",
            operation="get_metric_data",
            message=f"resposta XML inválida: {exc}",
            original_error=exc,
        ) from exc
    results: dict[str, MetricResult] = {}
    for element in root.iter():
        if _local_name(element.tag) != "member":
            continue
        children = {_local_name(child.tag): child for child in element}
        if "Id" not in children:
            continue
        query_id = (children["Id"].text or "").strip()
        if not query_id:
            continue
        timestamps: list[dt.datetime] = []
        values: list[float] = []
        for container_name, parser in (
            ("Timestamps", "timestamp"),
            ("Values", "value"),
        ):
            container = children.get(container_name)
            if container is None:
                continue
            for item in container:
                if _local_name(item.tag) != "member":
                    continue
                text = (item.text or "").strip()
                if not text:
                    continue
                if parser == "timestamp":
                    timestamps.append(_parse_timestamp(text))
                else:
                    values.append(float(text))
        points = [
            MetricPoint(timestamp=ts, value=val)
            for ts, val in zip(timestamps, values, strict=False)
        ]
        status = (
            children["StatusCode"].text
            if "StatusCode" in children and children["StatusCode"].text
            else "Complete"
        )
        results[query_id] = MetricResult(
            id=query_id,
            points=points,
            status_code=status.strip(),
        )
    return results


class CloudWatchMetricsReader:
    """Implementação padrão usando httpx + SigV4 + Query API XML."""

    def __init__(
        self,
        *,
        region: str = "us-east-2",
        endpoint_url: str = "",
        timeout: float = 10.0,
        credentials: AwsCredentialProvider | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._region = region or "us-east-2"
        self._endpoint_url = endpoint_url.strip()
        self._timeout = timeout
        self._credentials = credentials or AwsCredentialProvider(
            timeout=timeout
        )
        self._client = client

    def _endpoint(self) -> str:
        if self._endpoint_url:
            return self._endpoint_url.rstrip("/")
        return f"https://monitoring.{self._region}.amazonaws.com"

    def get_metric_data(
        self,
        queries: Sequence[MetricQuery],
        *,
        start: dt.datetime,
        end: dt.datetime,
    ) -> dict[str, MetricResult]:
        if not queries:
            return {}
        params = _build_params(queries, start=start, end=end)
        body = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        endpoint = self._endpoint()
        parsed = urllib.parse.urlparse(endpoint)
        host = parsed.netloc or parsed.path
        credentials = self._credentials.get()
        headers = sigv4_headers(
            method="POST",
            host=host,
            region=self._region,
            service=SERVICE_NAME,
            body=body,
            params=params,
            credentials=credentials,
        )
        try:
            if self._client is not None:
                response = self._client.post(
                    endpoint, content=body, headers=headers
                )
            else:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.post(
                        endpoint, content=body, headers=headers
                    )
        except httpx.HTTPError as exc:
            raise ExternalServiceError(
                service="cloudwatch",
                operation="get_metric_data",
                message=str(exc),
                original_error=exc,
            ) from exc
        if response.status_code >= 400:
            raise ExternalServiceError(
                service="cloudwatch",
                operation="get_metric_data",
                message=f"HTTP {response.status_code}: {response.text}",
            )
        return parse_get_metric_data_xml(response.text)
