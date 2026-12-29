from uuid import uuid4

from chirpstack_api import api
from linx_shared.clients.docker_provisioner import (
    DeprovisionedApplication,
    ProvisionedApplication,
    ProvisionerClientError,
)
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.security.credential_rotation import token_fingerprint


class FakeProvisionerClient:
    def __init__(self) -> None:
        self.deprovisioned: list[str] = []
        self.provisioned: list[dict] = []
        self.env: dict[str, dict] = {}
        self.error: ProvisionerClientError | None = None
        self.provision_error: ProvisionerClientError | None = None
        self.applied_version_override: int | None = None
        self.fingerprint_override: str | None = None

    def provision(self, app_id: str, **kwargs) -> ProvisionedApplication:
        if self.provision_error is not None:
            raise self.provision_error
        self.provisioned.append({"app_id": app_id, **kwargs})
        version = int(kwargs.get("credential_version", 0) or 0)
        if version <= 0:
            version = 1
        if self.applied_version_override is not None:
            applied = self.applied_version_override
        else:
            applied = version
        token = kwargs.get("app_service_token", "")
        fingerprint = (
            self.fingerprint_override
            if self.fingerprint_override is not None
            else token_fingerprint(token)
        )
        self.env[app_id] = {
            "APP_SERVICE_TOKEN": token,
            "RABBIT_URL": kwargs.get("rabbit_url", ""),
            "MQTT_USERNAME": kwargs.get("mqtt_username", ""),
            "MQTT_PASSWORD": kwargs.get("mqtt_password", ""),
            "APP_SERVICE_TOKEN_PREVIOUS": kwargs.get(
                "previous_app_service_token", ""
            ),
            "credential_version": version,
        }
        return ProvisionedApplication(
            container_id="container-1",
            port=8200,
            network=f"linx-app-{app_id}",
            image="linx-tenant-app:latest",
            status="running",
            created=True,
            mqtt_topic=f"application/{app_id}/device/+/event/up",
            applied_credential_version=applied,
            applied_token_fingerprint=fingerprint,
        )

    def deprovision(self, app_id: str) -> DeprovisionedApplication:
        if self.error is not None:
            raise self.error
        self.deprovisioned.append(app_id)
        return DeprovisionedApplication(
            network=f"linx-app-{app_id}",
            removed=True,
            containers_removed=1,
        )


class FakeRabbitMQClient:
    def __init__(self) -> None:
        self.users: dict[str, str] = {}
        self.permissions: dict[str, str] = {}
        self.deleted_users: list[str] = []
        self.queues: list[dict] = []
        self.error: ExternalServiceError | None = None

    def put_user(self, user: str, password: str) -> None:
        if self.error is not None:
            raise self.error
        self.users[user] = password

    def set_permissions(self, user: str, regex: str) -> None:
        if self.error is not None:
            raise self.error
        self.permissions[user] = regex

    def delete_user(self, user: str) -> None:
        if self.error is not None:
            raise self.error
        self.deleted_users.append(user)
        self.users.pop(user, None)
        self.permissions.pop(user, None)

    def list_queues(self) -> list[dict]:
        if self.error is not None:
            raise self.error
        return list(self.queues)


class FakeMqttAdminClient:
    def __init__(self) -> None:
        self.provisioned: list[tuple[str, str]] = []
        self.provisioned_versions: list[tuple[str, int, str]] = []
        self.deleted: list[str] = []
        self.deleted_versions: list[tuple[str, int]] = []
        self.purged_versions: list[tuple[str, list[int]]] = []
        self.clients: dict[tuple[str, int], str] = {}
        self.error: ExternalServiceError | None = None

    def provision_tenant(self, app_id: str, password: str) -> None:
        self.provision_tenant_version(app_id, 1, password)

    def provision_tenant_version(
        self, app_id: str, version: int, password: str
    ) -> None:
        if self.error is not None:
            raise self.error
        self.provisioned.append((app_id, password))
        self.provisioned_versions.append((app_id, version, password))
        self.clients[(app_id, version)] = password

    def delete_tenant(self, app_id: str) -> None:
        self.delete_tenant_version(app_id, 1)

    def delete_tenant_version(self, app_id: str, version: int) -> None:
        if self.error is not None:
            raise self.error
        self.deleted_versions.append((app_id, version))
        self.clients.pop((app_id, version), None)
        if app_id not in self.deleted:
            self.deleted.append(app_id)

    def delete_tenant_all(self, app_id: str, versions: list[int]) -> None:
        if self.error is not None:
            raise self.error
        for version in versions:
            self.deleted_versions.append((app_id, version))
            self.clients.pop((app_id, version), None)
        if app_id not in self.deleted:
            self.deleted.append(app_id)

    def purge_versions(self, app_id: str, versions: list[int]) -> None:
        if self.error is not None:
            raise self.error
        self.purged_versions.append((app_id, list(versions)))
        for version in versions:
            self.deleted_versions.append((app_id, version))
            self.clients.pop((app_id, version), None)


class FakeChirpStackClient:
    def __init__(self) -> None:
        self.tenants: list[dict] = []
        self.updated_tenants: list[tuple[str, str, str]] = []
        self.deleted_tenants: list[str] = []
        self.applications: list[dict] = []
        self.updated_applications: list[tuple[str, str, str]] = []
        self.deleted_applications: list[str] = []
        self.created: list[api.Device] = []
        self.deleted: list[str] = []
        self.created_keys: list[tuple[str, str]] = []
        self.profile_calls: list[str] = []
        self.profiles: list[api.DeviceProfileListItem] = []
        self.error: ExternalServiceError | None = None
        self.create_error: ExternalServiceError | None = None
        self.keys_error: ExternalServiceError | None = None
        self.profile_error: ExternalServiceError | None = None
        self.tenant_error: ExternalServiceError | None = None
        self.application_error: ExternalServiceError | None = None
        self.enqueued: list[tuple[str, bytes, int, bool]] = []
        self.enqueue_error: ExternalServiceError | None = None
        self.gateways: list[api.GatewayListItem] = []
        self.gateway_error: ExternalServiceError | None = None

    def create_tenant(self, name: str, description: str) -> str:
        if self.tenant_error is not None:
            raise self.tenant_error
        new_id = str(uuid4())
        self.tenants.append(
            {"id": new_id, "name": name, "description": description}
        )
        return new_id

    def update_tenant(
        self, tenant_id: str, name: str, description: str
    ) -> None:
        if self.tenant_error is not None:
            raise self.tenant_error
        self.updated_tenants.append((tenant_id, name, description))

    def delete_tenant(self, tenant_id: str) -> None:
        if self.tenant_error is not None:
            raise self.tenant_error
        self.deleted_tenants.append(tenant_id)

    def create_application(
        self, tenant_id: str, name: str, description: str
    ) -> str:
        if self.application_error is not None:
            raise self.application_error
        new_id = str(uuid4())
        self.applications.append(
            {
                "id": new_id,
                "tenant_id": tenant_id,
                "name": name,
                "description": description,
            }
        )
        return new_id

    def update_application(
        self, application_id: str, name: str, description: str
    ) -> None:
        if self.application_error is not None:
            raise self.application_error
        self.updated_applications.append((application_id, name, description))

    def delete_application(self, application_id: str) -> None:
        if self.application_error is not None:
            raise self.application_error
        self.deleted_applications.append(application_id)

    def create_device(self, device: api.Device) -> None:
        if self.create_error is not None:
            raise self.create_error
        if self.error is not None:
            raise self.error
        self.created.append(device)

    def create_device_for_app(
        self,
        dev_eui: str,
        application_id: str,
        device_profile_id: str,
        join_eui: str,
    ) -> None:
        self.create_device(
            api.Device(
                dev_eui=dev_eui,
                name=f"device-{dev_eui}",
                application_id=application_id,
                device_profile_id=device_profile_id,
                join_eui=join_eui,
            )
        )

    def create_device_keys(self, dev_eui: str, app_key: str) -> None:
        if self.keys_error is not None:
            raise self.keys_error
        self.created_keys.append((dev_eui, app_key))

    def delete_device(self, dev_eui: str) -> None:
        if self.error is not None:
            raise self.error
        self.deleted.append(dev_eui)

    def list_device_profiles(
        self, tenant_id: str
    ) -> list[api.DeviceProfileListItem]:
        self.profile_calls.append(tenant_id)
        if self.profile_error is not None:
            raise self.profile_error
        return self.profiles

    def enqueue(
        self, dev_eui: str, data: bytes, f_port: int, confirmed: bool
    ) -> None:
        if self.enqueue_error is not None:
            raise self.enqueue_error
        self.enqueued.append((dev_eui, data, f_port, confirmed))

    def list_gateways(self) -> list[api.GatewayListItem]:
        if self.gateway_error is not None:
            raise self.gateway_error
        return list(self.gateways)
