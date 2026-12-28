import os
from collections.abc import Generator

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

# Credenciais obrigatórias para o startup dos testes. Os defaults inseguros
# foram removidos do código (#210); aqui as envs são fornecidas antes de
# importar os módulos do serviço, para que a construção de Settings e da
# engine de banco não abortem durante a coleta. Valores de teste apenas.
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://linx:ci-db-pass@localhost:5432/linx"
)
os.environ.setdefault("APP_KEY_ENCRYPTION_KEY", "11" * 32)
# Testes nunca podem tocar um Redis real: força o storage em memória para o
# limiter global, independente do ambiente onde a suíte é executada.
os.environ["RATE_LIMIT_STORAGE_URI"] = "memory://"


def _generate_jwt_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


os.environ["JWT_PRIVATE_KEY"] = _generate_jwt_private_key()


@pytest.fixture(autouse=True)
def _fake_redis_for_auth_checks():
    """Redis em memória para checagens de revogação/versão (#446)."""
    import fakeredis

    from identity_api.main import app
    from identity_api.redis_client import get_redis

    fake = fakeredis.FakeRedis(decode_responses=True)

    def override():
        return fake

    app.dependency_overrides[get_redis] = override
    yield fake
    app.dependency_overrides.pop(get_redis, None)
    fake.flushall()


@pytest.fixture(autouse=True)
def service_token(monkeypatch) -> None:
    """Configura um SERVICE_TOKEN válido para todos os testes."""
    from linx_shared.core.config import settings as shared_settings

    from tests.auth import TOKEN

    monkeypatch.setattr(shared_settings, "service_token", TOKEN)


@pytest.fixture
def db_session() -> Generator[object, None, None]:
    """Abre uma transação isolada e compartilha a Session com o teste."""
    from linx_shared.db.base import engine, get_db
    from sqlalchemy.orm import Session

    from identity_api.main import app

    connection = engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
    )

    def override_get_db() -> Generator[Session, None, None]:
        yield session

    app.dependency_overrides[get_db] = override_get_db
    yield session
    app.dependency_overrides.pop(get_db, None)
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def rate_limiter_disabled():
    from identity_api.rate_limit import limiter

    previous = limiter.enabled
    limiter.enabled = False
    limiter.reset()
    yield
    limiter.reset()
    limiter.enabled = previous


@pytest.fixture
def rate_limiter_enabled():
    from identity_api.rate_limit import limiter

    limiter.reset()
    limiter.enabled = True
    yield limiter
    limiter.enabled = False
    limiter.reset()
