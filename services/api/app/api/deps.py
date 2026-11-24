import uuid
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthError
from app.core.security import decode_token
from app.db.models import User
from app.db.repositories.users import SqlUserRepository, UserRepository
from app.db.session import get_db

_bearer = HTTPBearer(auto_error=False)


def get_user_repo(db: Annotated[AsyncSession, Depends(get_db)]) -> UserRepository:
    return SqlUserRepository(db)


UserRepoDep = Annotated[UserRepository, Depends(get_user_repo)]


async def get_current_user(
    repo: UserRepoDep,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if creds is None:
        raise AuthError("Not authenticated")
    payload = decode_token(creds.credentials, "access")
    try:
        user_id = uuid.UUID(payload["sub"])
    except ValueError as exc:
        raise AuthError("Invalid token subject") from exc
    user = await repo.get_by_id(user_id)
    if user is None:
        raise AuthError("User no longer exists")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
