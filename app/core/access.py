"""Who may read what: a user's access groups (roles + departments) and the matching search filter.

The filter is always applied *inside* the Qdrant query (both dense and sparse searches), so a
passage the user may not read is never even a candidate. It is never applied afterwards.

A passage is readable when BOTH hold:
- one of the user's roles is in the passage's `allowed_roles`, or the passage allows "all";
- the passage's department is one of the user's departments, or the user has "all" departments.
"""

from dataclasses import dataclass

from qdrant_client import models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import User
from app.core.security import hash_password, verify_password

log = get_logger(__name__)


class AccessDenied(Exception):
    """The user is unknown, inactive, or has no access groups. Never means "search everything"."""


def _norm(values) -> tuple[str, ...]:
    return tuple(sorted({str(v).strip().lower() for v in values if str(v).strip()}))


@dataclass(frozen=True)
class AccessScope:
    """A user's access groups, normalised (lower-case, sorted, no duplicates)."""

    username: str
    roles: tuple[str, ...]
    departments: tuple[str, ...]

    @classmethod
    def of(cls, username: str, roles, departments) -> "AccessScope":
        scope = cls(username, _norm(roles), _norm(departments))
        if not scope.roles or not scope.departments:
            raise AccessDenied(f"user '{username}' has no roles or no departments")
        return scope

    def all_departments(self, settings: Settings | None = None) -> bool:
        s = settings or get_settings()
        return s.all_departments.lower() in self.departments

    def cache_key_part(self) -> str:
        return f"roles={','.join(self.roles)};departments={','.join(self.departments)}"

    def can_read(self, payload: dict, settings: Settings | None = None) -> bool:
        """The same rule as `qdrant_filter`, for checking results in tests and logs."""
        s = settings or get_settings()
        allowed = {str(r).lower() for r in payload.get("allowed_roles", [])}
        role_ok = s.everyone_role.lower() in allowed or bool(allowed & set(self.roles))
        dept = str(payload.get("department", "")).lower()
        dept_ok = self.all_departments(s) or dept in self.departments
        return role_ok and dept_ok

    def qdrant_filter(self, settings: Settings | None = None) -> models.Filter:
        s = settings or get_settings()
        must: list[models.Condition] = [
            models.FieldCondition(
                key="allowed_roles",
                match=models.MatchAny(any=sorted({*self.roles, s.everyone_role.lower()})),
            )
        ]
        if not self.all_departments(s):
            # Department names are stored as written ("HR"); match the configured spelling.
            names = {d for d in s.departments if d.lower() in self.departments}
            names |= set(self.departments)
            must.append(
                models.FieldCondition(key="department", match=models.MatchAny(any=sorted(names)))
            )
        return models.Filter(must=must)


async def load_scope(sessionmaker: async_sessionmaker[AsyncSession], username: str) -> AccessScope:
    async with sessionmaker() as session:
        user = (
            await session.execute(select(User).where(User.username == username))
        ).scalar_one_or_none()
    if user is None:
        raise AccessDenied(f"unknown user '{username}'")
    if not user.is_active:
        raise AccessDenied(f"user '{username}' is not active")
    return AccessScope.of(user.username, user.roles, user.departments)


async def seed_users(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings | None = None
) -> list[tuple[str, str]]:
    """Create or update the demo users from config. Safe to repeat. Returns (username, action).

    Demo passwords are public, so they are only set when app_env is "development"."""
    s = settings or get_settings()
    done: list[tuple[str, str]] = []
    async with sessionmaker() as session:
        for spec in s.demo_users:
            AccessScope.of(spec["username"], spec["roles"], spec["departments"])  # validate
            user = (
                await session.execute(select(User).where(User.username == spec["username"]))
            ).scalar_one_or_none()
            fields = {
                "display_name": spec.get("display_name"),
                "roles": list(spec["roles"]),
                "departments": list(spec["departments"]),
                "is_active": True,
            }
            password = spec.get("password") if s.app_env == "development" else None
            if user is None:
                user = User(username=spec["username"], **fields)
                if password:
                    user.password_hash = hash_password(password, s)
                session.add(user)
                done.append((spec["username"], "created"))
                continue
            changed = any(getattr(user, k) != v for k, v in fields.items())
            for k, v in fields.items():
                setattr(user, k, v)
            if password and not verify_password(password, user.password_hash):
                user.password_hash = hash_password(password, s)
                changed = True
            done.append((spec["username"], "updated" if changed else "unchanged"))
        await session.commit()
    log.info("users_seeded", users=done)
    return done
