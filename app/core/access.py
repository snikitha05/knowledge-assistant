"""Who may read what: a user's access groups (roles + departments) and the matching search filter.

The filter is always applied *inside* the Qdrant query (both dense and sparse searches), so a
passage the user may not read is never even a candidate. It is never applied afterwards.

A company passage (no `owner_id`) is readable when BOTH hold:
- one of the user's roles is in the passage's `allowed_roles`, or the passage allows "all";
- the passage's department is one of the user's departments, or the user has "all" departments.

A private passage ("My documents", Step 9b: `owner_id` is set) is readable by its owner only.
No role or department reaches it, not even an admin with every department. Private passages
also carry no allowed roles, so the company rule could not match them even on its own.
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
OWNER_KEY = "owner_id"  # payload field of private passages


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
    # The user's id: their own private files are searched too. None = company documents only
    # (evaluation, `make search`).
    user_id: str | None = None

    @classmethod
    def of(cls, username: str, roles, departments, user_id=None) -> "AccessScope":
        uid = str(user_id).strip() if user_id else None
        scope = cls(username, _norm(roles), _norm(departments), uid or None)
        if not scope.roles or not scope.departments:
            raise AccessDenied(f"user '{username}' has no roles or no departments")
        return scope

    def all_departments(self, settings: Settings | None = None) -> bool:
        s = settings or get_settings()
        return s.all_departments.lower() in self.departments

    def cache_key_part(self) -> str:
        # The user id is part of the key: two people with the same roles have different files.
        return (f"roles={','.join(self.roles)};departments={','.join(self.departments)};"
                f"owner={self.user_id or '-'}")  # fmt: skip

    def can_read(self, payload: dict, settings: Settings | None = None) -> bool:
        """The same rule as `qdrant_filter`, for checking results in tests and logs."""
        s = settings or get_settings()
        owner = payload.get("owner_id")
        if owner:
            return self.user_id is not None and str(owner) == self.user_id
        allowed = {str(r).lower() for r in payload.get("allowed_roles", [])}
        role_ok = s.everyone_role.lower() in allowed or bool(allowed & set(self.roles))
        dept = str(payload.get("department", "")).lower()
        dept_ok = self.all_departments(s) or dept in self.departments
        return role_ok and dept_ok

    def qdrant_filter(self, settings: Settings | None = None) -> models.Filter:
        """(company passage AND role AND department) OR (my own private passage)."""
        s = settings or get_settings()
        company = self._company_filter(s)
        if not self.user_id:
            return company
        mine = models.Filter(
            must=[models.FieldCondition(key=OWNER_KEY, match=models.MatchValue(value=self.user_id))]
        )
        return models.Filter(should=[company, mine])

    def _company_filter(self, s: Settings) -> models.Filter:
        must: list[models.Condition] = [
            # Company passages have no owner (older points have no such field at all).
            models.IsEmptyCondition(is_empty=models.PayloadField(key=OWNER_KEY)),
            models.FieldCondition(
                key="allowed_roles",
                match=models.MatchAny(any=sorted({*self.roles, s.everyone_role.lower()})),
            ),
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
    return AccessScope.of(user.username, user.roles, user.departments, user.id)


async def seed_users(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings | None = None
) -> list[tuple[str, str]]:
    """Create or update the demo users from config. Safe to repeat. Returns (username, action).

    Passwords come from .env (`demo_password`) and are only set when app_env is "development"."""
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
            password = s.demo_password(spec["username"]) if s.app_env == "development" else None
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
            elif s.app_env == "development" and not password and user.password_hash:
                # No password in .env any more: an old one (e.g. once written in the code) must
                # stop working, so the login is closed until DEMO_PASSWORD_<USERNAME> is set.
                user.password_hash = None
                changed = True
            done.append((spec["username"], "updated" if changed else "unchanged"))
        await session.commit()
    log.info("users_seeded", users=done)
    return done
