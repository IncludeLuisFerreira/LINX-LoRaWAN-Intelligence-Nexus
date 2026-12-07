# Downlink Payload Decode-once Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Decode and validate a downlink's base64 payload once, then reuse the validated bytes in the route.

**Architecture:** Add one private decoding helper in `DownlinkCreate`'s schema module. An after-model validator stores its result in a Pydantic `PrivateAttr`; the existing `decoded_payload()` method returns that cached value. The JSON contract and route call remain unchanged.

**Tech Stack:** Python 3.12, Pydantic 2, FastAPI, pytest, Poetry.

---

## Files and responsibilities

- Modify `linx_core/services/control_api/src/control_api/schemas.py` to centralize strict base64 decoding, validation, and cached bytes.
- Test `linx_core/services/control_api/tests/test_schemas.py` for exactly one decoder call and preserved validation failures.
- Reuse `linx_core/services/control_api/tests/test_downlinks.py` to verify the route still returns 422 for rejected payloads and enqueues valid bytes.

The existing downlink route needs no source changes: it already calls `payload.decoded_payload()`.

### Task 1: Cache validated downlink bytes

**Files:**
- Modify: `linx_core/services/control_api/tests/test_schemas.py`
- Modify: `linx_core/services/control_api/src/control_api/schemas.py`

- [ ] **Step 1: Add a regression test that counts decoding**

Add these imports to `tests/test_schemas.py`:

```python
import control_api.schemas as schemas
from control_api.schemas import DownlinkCreate, RuleCreate
```

Add the one-decode test:

```python
def test_downlink_payload_is_decoded_only_once(monkeypatch):
    calls: list[str] = []
    original_b64decode = schemas.base64.b64decode

    def spy(value: str, *args, **kwargs):
        calls.append(value)
        return original_b64decode(value, *args, **kwargs)

    monkeypatch.setattr(schemas.base64, "b64decode", spy)
    payload = DownlinkCreate(
        dev_eui="aabbccddeeff0011",
        payload="AQID",
    )

    assert payload.decoded_payload() == b"\x01\x02\x03"
    assert calls == ["AQID"]
```

Also add validation regressions:

```python
@pytest.mark.parametrize("payload", ["not base64!", "AQ ID", ""])
def test_downlink_rejects_invalid_or_empty_payload(payload):
    with pytest.raises(ValidationError):
        DownlinkCreate(
            dev_eui="aabbccddeeff0011",
            payload=payload,
        )


def test_downlink_rejects_payload_over_limit():
    oversized = base64.b64encode(b"a" * 243).decode()

    with pytest.raises(ValidationError):
        DownlinkCreate(
            dev_eui="aabbccddeeff0011",
            payload=oversized,
        )
```

The test module already imports `pytest` and `ValidationError`; add
`base64` for the oversized-payload case.

- [ ] **Step 2: Run the focused test and confirm it fails**

Run from the repository root:

```bash
poetry -C linx_core/services/control_api run pytest tests/test_schemas.py::test_downlink_payload_is_decoded_only_once -q
```

Expected before implementation: the test fails because the current validator
and `decoded_payload()` each call `base64.b64decode`.

- [ ] **Step 3: Extract strict decode/validation and cache the result**

In `schemas.py`, import `PrivateAttr` and `model_validator` from Pydantic and
replace the current payload field validator and decoder method with:

```python
def _decode_downlink_payload(value: str) -> bytes:
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ValueError("payload must be valid base64") from exc
    if not decoded:
        raise ValueError("payload must not be empty")
    if len(decoded) > _MAX_DOWNLINK_BYTES:
        raise ValueError(
            f"payload must be at most {_MAX_DOWNLINK_BYTES} bytes"
        )
    return decoded
```

Add this private attribute and validator to `DownlinkCreate`; retain the
existing payload field definition and `dev_eui` validator:

```python
    _payload_bytes: bytes = PrivateAttr()

    @model_validator(mode="after")
    def _cache_decoded_payload(self) -> "DownlinkCreate":
        self._payload_bytes = _decode_downlink_payload(self.payload)
        return self

    def decoded_payload(self) -> bytes:
        return self._payload_bytes
```

- [ ] **Step 4: Run schema and route regression tests**

Run:

```bash
poetry -C linx_core/services/control_api run pytest tests/test_schemas.py tests/test_downlinks.py -q
```

Expected: PASS. The spy observes one decode, schema validation continues to
reject invalid/empty/oversized payloads, and route tests verify 422 responses
and valid enqueue behavior.

- [ ] **Step 5: Run non-mutating style and type checks**

Run:

```bash
poetry -C linx_core/services/control_api run task lint-check
poetry -C linx_core/services/control_api run mypy src/ tests/
poetry -C linx_core/services/control_api run flake8 src/ tests/
```

Expected: all checks pass without changing files.

- [ ] **Step 6: Commit only after explicit user authorization**

Before any commit, re-check `git status --short`, inspect the complete staged
diff, and stage only the two issue #356 files explicitly. Do not commit or
push until the user expressly authorizes it. If authorized, use a
Conventional Commit referencing #356:

```bash
git add linx_core/services/control_api/src/control_api/schemas.py \
        linx_core/services/control_api/tests/test_schemas.py
git commit -m "refactor(control-api): decodifica payload uma vez (#356)"
```
