# Downlink Enqueue (`POST /api/v1/downlinks`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Validar `downlink:create` e enfileirar comandos no ChirpStack via `DeviceQueueService.Enqueue`, respondendo `202 {"status": "queued"}`.

**Architecture:** Rota FastAPI no `control_api` resolve o device local por `dev_eui`, valida o tenant dono via `ensure_tenant_access`, exige a claim `downlink:create` e delega ao `ChirpStackClient`. O `identity_api` passa a emitir essa claim. Erros de gRPC viram `502`.

**Tech Stack:** Python 3.12, FastAPI 0.141, Pydantic 2, `chirpstack-api` 4.19, grpcio, pytest, SQLAlchemy.

**Spec:** `docs/superpowers/specs/2026-12-06-issue-91-downlinks-design.md`

## Global Constraints

- HTTP de sucesso é `202` e o corpo é exatamente `{"status": "queued"}`.
- `payload` é base64 estrito; bytes decodificados ≤ 242.
- `f_port` ∈ 1..223 (default 1); `confirmed` default `false`.
- `dev_eui` deve casar `^[0-9a-fA-F]{16}$` e é normalizado para minúsculo.
- Sem `downlink:create` ou device de outro tenant → `403`; device ausente → `404`; gRPC → `502`.
- `X-Service-Token` e `is_admin=true` têm bypass de permissão; o escopo de tenant continua valendo para JWT de usuário.
- Comandos de validação (via Poetry do serviço):
  - `poetry -C linx_core/services/control_api run pytest`
  - `poetry -C linx_core/services/control_api run task lint` (`black`, `isort`, `mypy`, `flake8`)
  - `poetry -C linx_core/services/identity_api run pytest`

## Review Focus

- Base64 com lixo/whitespace deve retornar `422`, nunca chegar ao ChirpStack.
- Permissão ausente não pode executar lookup nem enqueue (efeito colateral zero).
- Device de outro tenant não pode ser acionado nem vazar existência além do `403`.
- `f_port` 0/224 e payload >242 bytes devem ser rejeitados antes do RPC.
- Falha de gRPC não pode escapar como 500 não tratado.

---

### Task 1: `ChirpStackClient.enqueue`

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/chirpstack.py`
- Test: `linx_core/services/control_api/tests/test_chirpstack_client.py`

**Interfaces:**
- Produces: `ChirpStackClient.enqueue(self, dev_eui: str, data: bytes, f_port: int, confirmed: bool) -> None`, lançando `linx_shared.core.exceptions.ExternalServiceError(service="chirpstack", operation="enqueue")` em `grpc.RpcError`.

- [ ] **Step 1: Write the failing tests**

```python
def test_enqueue_builds_queue_item_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(
        api, "DeviceQueueServiceStub", lambda channel: fake_stub
    )
    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    client.enqueue("1122334455667788", b"\x01\x02", 10, True)

    args, kwargs = fake_stub.Enqueue.call_args
    item = args[0].queue_item
    assert item.dev_eui == "1122334455667788"
    assert item.data == b"\x01\x02"
    assert item.f_port == 10
    assert item.confirmed is True
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_enqueue_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Enqueue.side_effect = _FakeRpcError()
    monkeypatch.setattr(
        api, "DeviceQueueServiceStub", lambda channel: fake_stub
    )
    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.enqueue("1122334455667788", b"\x01", 1, False)

    error = exc_info.value
    assert error.operation == "enqueue"
    assert error.message == "grpc down"
    assert isinstance(error.original_error, grpc.RpcError)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_chirpstack_client.py -k enqueue -v`
Expected: FAIL (`AttributeError: ... enqueue`).

- [ ] **Step 3: Implement `enqueue`**

Adicione ao `ChirpStackClient` o método abaixo, espelhando o tratamento de
erro dos métodos existentes:

```python
def enqueue(
    self,
    dev_eui: str,
    data: bytes,
    f_port: int,
    confirmed: bool,
) -> None:
    stub = api.DeviceQueueServiceStub(self._channel)
    request = api.EnqueueDeviceQueueItemRequest(
        queue_item=api.DeviceQueueItem(
            dev_eui=dev_eui,
            data=data,
            f_port=f_port,
            confirmed=confirmed,
        )
    )
    try:
        stub.Enqueue(request, metadata=self._metadata())
    except grpc.RpcError as exc:
        raise ExternalServiceError(
            service="chirpstack",
            operation="enqueue",
            message=str(exc.details() or exc),
            original_error=exc,
        ) from exc
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_chirpstack_client.py -k enqueue -v`
Expected: PASS (2 testes).

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/chirpstack.py \
        linx_core/services/control_api/tests/test_chirpstack_client.py
git commit -m "feat(control-api): enqueue downlink no client ChirpStack (#91)"
```

---

### Task 2: Permissão `downlink:create`

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/authorization.py`
- Modify: `linx_core/services/identity_api/src/identity_api/security.py`
- Test: `linx_core/services/identity_api/tests/test_security.py`
- Test: `linx_core/services/control_api/tests/test_auth.py` (ou novo `test_authorization.py`)

**Interfaces:**
- Produces: `require_permission(permission: str)` em `control_api.authorization`, retornando dependency FastAPI que devolve `dict | None` (principal) e levanta `HTTPException(403, detail=f"Missing permission: {permission}")`.
- Produces: claim `downlink:create` no access token do `identity_api` para admin global, tenant admin e device admin.

- [ ] **Step 1: Write failing tests**

Em `linx_core/services/identity_api/tests/test_security.py`:

```python
def test_access_token_allows_downlink_for_device_admin(db_session):
    user = _user()
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    tenant = Tenant(id=uuid4(), name="Tenant Downlink", description="")
    db_session.add(tenant)
    db_session.add(
        TenantUser(
            tenant_id=tenant.id,
            user_id=user.id,
            is_device_admin=True,
        )
    )
    db_session.commit()

    permissions = _claims(create_access_token(user, db_session))["permissions"]

    assert "downlink:create" in permissions
```

Em `linx_core/services/control_api/tests/test_authorization.py` (novo):

```python
import pytest
from fastapi import HTTPException

from control_api.authorization import require_permission


def test_require_permission_allows_service_principal():
    dependency = require_permission("downlink:create")
    assert dependency(principal=None) is None


def test_require_permission_allows_admin():
    dependency = require_permission("downlink:create")
    principal = {"is_admin": True, "permissions": []}
    assert dependency(principal=principal) is principal


def test_require_permission_rejects_missing_claim():
    dependency = require_permission("downlink:create")
    with pytest.raises(HTTPException) as exc_info:
        dependency(principal={"is_admin": False, "permissions": []})
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Missing permission: downlink:create"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```
poetry -C linx_core/services/identity_api run pytest tests/test_security.py -k downlink -v
poetry -C linx_core/services/control_api run pytest tests/test_authorization.py -v
```
Expected: FAIL (claim ausente; `require_permission` inexistente).

- [ ] **Step 3: Implement**

Em `control_api/authorization.py`, importe `Depends` e `get_current_principal` e
adicione:

```python
def require_permission(permission: str):
    """Dependency factory que exige uma claim literal de permissão.

    Token de serviço (``principal is None``) e admin global têm bypass.
    """
    def dependency(
        principal: dict[str, Any] | None = Depends(get_current_principal),
    ) -> dict[str, Any] | None:
        if principal is None or principal.get("is_admin") is True:
            return principal
        if permission not in _permissions(principal):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {permission}",
            )
        return principal

    return dependency
```

Em `identity_api/security.py`:
- adicione `"downlink:create"` a `ADMIN_PERMISSIONS`;
- em `_permissions_for_user`, adicione a claim quando o vínculo for
  `membership.is_admin` ou `membership.is_device_admin` (fora do `if` que
  adiciona `tenant:...:admin`, para ambos receberem).

- [ ] **Step 4: Run tests to verify they pass**

Run:
```
poetry -C linx_core/services/identity_api run pytest tests/test_security.py -v
poetry -C linx_core/services/control_api run pytest tests/test_authorization.py -v
```
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/authorization.py \
        linx_core/services/control_api/tests/test_authorization.py \
        linx_core/services/identity_api/src/identity_api/security.py \
        linx_core/services/identity_api/tests/test_security.py
git commit -m "feat(auth): permissão downlink:create (#91)"
```

---

### Task 3: Schema, rota e registro

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/schemas.py`
- Create: `linx_core/services/control_api/src/control_api/routes/downlinks.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Modify: `linx_core/services/control_api/tests/fakes.py`
- Test: `linx_core/services/control_api/tests/test_downlinks.py`

**Interfaces:**
- Consumes: `ChirpStackClient.enqueue(...)` (Task 1); `require_permission` (Task 2); `ensure_tenant_access`.
- Produces: `DownlinkCreate(dev_eui: str, payload: str, f_port: int = 1, confirmed: bool = False)` com `model_config = ConfigDict(extra="forbid")`; `DownlinkResponse(status: Literal["queued"])`; rota `POST /api/v1/downlinks`.

- [ ] **Step 1: Write the failing tests**

Adicione ao `FakeChirpStackClient` (fakes.py):

```python
class FakeChirpStackClient:
    def __init__(self) -> None:
        ...
        self.enqueued: list[tuple[str, bytes, int, bool]] = []
        self.enqueue_error: ExternalServiceError | None = None

    def enqueue(
        self, dev_eui: str, data: bytes, f_port: int, confirmed: bool
    ) -> None:
        if self.enqueue_error is not None:
            raise self.enqueue_error
        self.enqueued.append((dev_eui, data, f_port, confirmed))
```

Crie `test_downlinks.py` com os cenários (fixture no estilo de
`test_devices.py`: transação revertida, override de `get_db` e
`get_chirpstack_client`, helpers para tenant/app/device e JWT):

1. `test_enqueue_downlink_with_service_token_returns_202` — device criado,
   POST `{"dev_eui": ..., "payload": "AQID", "f_port": 10, "confirmed": true}`
   → `202`, corpo exato `{"status": "queued"}`, fake recebe
   `(dev_eui, b"\x01\x02\x03", 10, True)`.
2. `test_enqueue_downlink_with_jwt_permission_returns_202` — JWT com
   `permissions=["downlink:create", f"tenant:{tenant_id}:read"]` → `202`.
3. `test_enqueue_downlink_without_permission_is_forbidden` — JWT com apenas
   `tenant:{id}:read` e `device:{id}:create` → `403`, `fake.enqueued == []`.
4. `test_enqueue_downlink_of_other_tenant_is_forbidden` — JWT com
   `downlink:create` e read de outro tenant → `403`, `fake.enqueued == []`.
5. `test_enqueue_downlink_unknown_device_returns_404`.
6. `test_enqueue_downlink_invalid_base64_returns_422`.
7. `test_enqueue_downlink_f_port_out_of_range_returns_422` (`0` e `224`).
8. `test_enqueue_downlink_chirpstack_failure_returns_502` — `enqueue_error`
   setado → `502` e detail contendo a mensagem.

- [ ] **Step 2: Run tests to verify they fail**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlinks.py -v`
Expected: FAIL (rota 404/405; schema inexistente).

- [ ] **Step 3: Implement**

`schemas.py` — adicione imports (`base64`, `binascii`, `Literal` já existe) e:

```python
_HEX16 = r"^[0-9a-fA-F]{16}$"
_MAX_DOWNLINK_BYTES = 242


class DownlinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dev_eui: str = Field(pattern=_HEX16)
    payload: str = Field(min_length=1)
    f_port: int = Field(default=1, ge=1, le=223)
    confirmed: bool = False

    @field_validator("dev_eui")
    @classmethod
    def _normalize_dev_eui(cls, value: str) -> str:
        return value.lower()

    @field_validator("payload")
    @classmethod
    def _decode_payload(cls, value: str) -> str:
        # valida aqui para o 422 sair antes do enqueue
        ...
```

O validador deve decodificar com `base64.b64decode(value, validate=True)`,
rejeitar `binascii.Error`, valor vazio e >242 bytes com `ValueError`. Exponha
os bytes decodificados no model (ex.: método
`decoded_payload(self) -> bytes` ou campo privado recalculado na rota) — a
rota precisa dos bytes crus.

`routes/downlinks.py`:

```python
router = APIRouter(prefix="/api/v1", tags=["Downlink"])


@router.post(
    "/downlinks",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DownlinkResponse,
)
def create_downlink(
    payload: DownlinkCreate,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict | None = Depends(require_permission("downlink:create")),
) -> DownlinkResponse:
    device = db.scalar(select(Device).where(Device.dev_eui == payload.dev_eui))
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found!",
        )
    application = db.get(Application, device.app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    ensure_tenant_access(principal, application.tenant_id, write=True, device_write=True)
    try:
        chirpstack.enqueue(
            dev_eui=device.dev_eui,
            data=payload.decoded_payload(),
            f_port=payload.f_port,
            confirmed=payload.confirmed,
        )
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to enqueue downlink in ChirpStack: {exc.message}",
        ) from exc
    return DownlinkResponse(status="queued")
```

`main.py`: importe `from control_api.routes.downlinks import router as downlinks_router`
e registre `application.include_router(downlinks_router)` junto aos demais.

- [ ] **Step 4: Run tests to verify they pass**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlinks.py -v`
Expected: PASS (8 cenários).

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/schemas.py \
        linx_core/services/control_api/src/control_api/routes/downlinks.py \
        linx_core/services/control_api/src/control_api/main.py \
        linx_core/services/control_api/tests/fakes.py \
        linx_core/services/control_api/tests/test_downlinks.py
git commit -m "feat(control-api): endpoint POST /api/v1/downlinks (#91)"
```

---

### Task 4: Suíte completa e lint

**Files:** nenhum novo.

- [ ] **Step 1: Rodar suíte do control_api**

Run: `poetry -C linx_core/services/control_api run pytest -q`
Expected: PASS, sem regressões.

- [ ] **Step 2: Rodar suíte do identity_api**

Run: `poetry -C linx_core/services/identity_api run pytest -q`
Expected: PASS.

- [ ] **Step 3: Lint/typecheck do control_api**

Run: `poetry -C linx_core/services/control_api run task lint`
Expected: black/isort/mypy/flake8 sem erros.

- [ ] **Step 4: Lint/typecheck do identity_api**

Run: `poetry -C linx_core/services/identity_api run task lint`
Expected: sem erros.

- [ ] **Step 5: Commit de ajustes (se houver)**

```bash
git add <arquivos ajustados>
git commit -m "chore(control-api): lint e testes do downlink (#91)"
```
