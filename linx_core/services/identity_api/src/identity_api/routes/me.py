"""Rotas self-service do usuário autenticado (`/api/v1/me`).

Separadas do router `/api/v1/user` (admin-only) para que o próprio usuário
possa ler e atualizar seus dados pessoais sem privilégio de administrador.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.db.base import get_db
from linx_shared.models.user import User
from linx_shared.schemas.user import UserResponse, UserUpdate
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from identity_api.routes.user import _raise_email_conflict
from identity_api.security import get_current_principal, hash_password

router = APIRouter(prefix="/api/v1", tags=["Me"])

_ALLOWED_FIELDS = {"email", "password", "note"}


def _current_user(
    principal: User | None = Depends(get_current_principal),
) -> User:
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
        )
    return principal


@router.get("/me", response_model=UserResponse)
def get_me(user: User = Depends(_current_user)) -> User:
    return user


@router.patch("/me", response_model=UserResponse)
def update_me(
    payload: UserUpdate,
    user: User = Depends(_current_user),
    db: Session = Depends(get_db),
) -> User:
    for key, value in payload.model_dump(exclude_unset=True).items():
        if key not in _ALLOWED_FIELDS or value is None:
            continue
        if key == "password":
            user.password_hash = hash_password(value)
        else:
            setattr(user, key, value)

    try:
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        _raise_email_conflict(db, exc)
    return user
