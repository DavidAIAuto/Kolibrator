"""User persistence behind a small protocol so auth routes are testable without Postgres."""

import uuid
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError
from app.db.models import NotificationPreference, User


class UserRepository(Protocol):
    async def get_by_email(self, email: str) -> User | None: ...
    async def get_by_id(self, user_id: uuid.UUID) -> User | None: ...
    async def create(self, *, email: str, password_hash: str, timezone: str) -> User: ...
    async def update_password_hash(self, user: User, password_hash: str) -> None: ...


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(select(User).where(User.email == email.lower()))
        return result.scalar_one_or_none()

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return await self.session.get(User, user_id)

    async def create(self, *, email: str, password_hash: str, timezone: str) -> User:
        user = User(email=email.lower(), password_hash=password_hash, timezone=timezone)
        self.session.add(user)
        try:
            await self.session.flush()
            self.session.add(NotificationPreference(user_id=user.id))
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError("Email already registered") from exc
        await self.session.refresh(user)
        return user

    async def update_password_hash(self, user: User, password_hash: str) -> None:
        user.password_hash = password_hash
        await self.session.commit()
