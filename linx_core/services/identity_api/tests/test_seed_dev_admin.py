from linx_shared.models.user import User
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from identity_api.security import verify_password
from identity_api.seed_dev_admin import seed_dev_admin


def _count(db: Session, email: str) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(User)
            .where(func.lower(User.email) == email.lower())
        )
        or 0
    )


def test_seed_dev_admin_creates_loginable_admin(db_session: Session) -> None:
    user = seed_dev_admin(
        db_session, "Dev.Admin@Linx.local", "senha-forte-123"
    )

    assert user.email == "dev.admin@linx.local"
    assert user.is_admin is True
    assert user.is_active is True
    assert user.email_verified is True
    assert verify_password("senha-forte-123", user.password_hash) is True


def test_seed_dev_admin_is_idempotent_and_updates_password(
    db_session: Session,
) -> None:
    email = "repeat@linx.local"

    first = seed_dev_admin(db_session, email, "primeira-senha")
    second = seed_dev_admin(db_session, email, "segunda-senha")

    assert first.id == second.id
    assert _count(db_session, email) == 1
    assert verify_password("segunda-senha", second.password_hash) is True
    assert verify_password("primeira-senha", second.password_hash) is False
