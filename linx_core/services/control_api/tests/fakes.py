from uuid import uuid4

from chirpstack_api import api
from linx_shared.clients.docker_provisioner import (
    DeprovisionedApplication,
    ProvisionerClientError,
)
from linx_shared.core.exceptions import ExternalServiceError


class FakeProvisionerClient:
    def __init__(self) -> None:
        self.deprovisioned: list[str] = []
        self.error: ProvisionerClientError | None = None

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


class FakeMqttAdminClient:
    def __init__(self) -> None:
        self.provisioned: list[tuple[str, str]] = []
        self.deleted: list[str] = []
        self.error: ExternalServiceError | None = None

    def provision_tenant(self, app_id: str, password: str) -> None:
        if self.error is not None:
            raise self.error
        self.provisioned.append((app_id, password))

    def delete_tenant(self, app_id: str) -> None:
        if self.error is not None:
            raise self.error
        self.deleted.append(app_id)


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
