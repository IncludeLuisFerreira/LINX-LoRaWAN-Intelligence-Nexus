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


def test_require_permission_allows_present_claim():
    dependency = require_permission("downlink:create")
    principal = {"is_admin": False, "permissions": ["downlink:create"]}

    assert dependency(principal=principal) is principal


def test_require_permission_rejects_missing_claim():
    dependency = require_permission("downlink:create")

    with pytest.raises(HTTPException) as exc_info:
        dependency(principal={"is_admin": False, "permissions": []})

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Missing permission: downlink:create"
