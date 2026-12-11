"""Create a user, or change an existing user's roles, departments or password.

Usage:
    uv run python scripts/create_user.py USERNAME --roles hr,admin --departments all
    uv run python scripts/create_user.py USERNAME --password-only        (new password only)
    uv run python scripts/create_user.py USERNAME --deactivate

The password is asked for twice without showing it (or read from the environment variable
NEW_USER_PASSWORD, for scripts). It is stored only as a bcrypt hash.
"""

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.access import AccessScope  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.core.models import User  # noqa: E402
from app.core.security import PasswordError, check_password_rules, hash_password  # noqa: E402


def split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def ask_password() -> str:
    if os.environ.get("NEW_USER_PASSWORD"):
        return os.environ["NEW_USER_PASSWORD"]
    first = getpass.getpass("New password: ")
    if first != getpass.getpass("Same password again: "):
        raise PasswordError("the two passwords are different")
    return first


async def main(args) -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    try:
        async with make_sessionmaker(engine)() as session:
            user = (
                await session.execute(select(User).where(User.username == args.username))
            ).scalar_one_or_none()
            if user is None and (args.password_only or args.deactivate):
                print(f"No user called '{args.username}'.")
                return 1
            if args.deactivate:
                user.is_active = False
                await session.commit()
                print(f"'{args.username}' can no longer log in.")
                return 0
            password = None
            if user is None or args.password_only or args.new_password:
                password = ask_password()
                check_password_rules(password, s)
            roles, departments = split(args.roles), split(args.departments)
            if user is None:
                if not roles or not departments:
                    print("A new user needs --roles and --departments.")
                    return 1
                AccessScope.of(args.username, roles, departments)
                user = User(username=args.username, display_name=args.display_name,
                            roles=roles, departments=departments, is_active=True)  # fmt: skip
                session.add(user)
                action = "created"
            else:
                if roles:
                    user.roles = roles
                if departments:
                    user.departments = departments
                if args.display_name:
                    user.display_name = args.display_name
                user.is_active = True
                action = "updated"
            if password:
                user.password_hash = hash_password(password, s)
            await session.commit()
            print(f"User '{user.username}' {action}: roles {', '.join(user.roles)}; "
                  f"departments {', '.join(user.departments)}.")  # fmt: skip
            return 0
    except PasswordError as exc:
        print(f"Password not accepted: {exc}.")
        return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("username")
    p.add_argument("--roles", help="comma-separated, e.g. hr,admin")
    p.add_argument("--departments", help="comma-separated, e.g. HR,General (or all)")
    p.add_argument("--display-name")
    p.add_argument("--new-password", action="store_true", help="also set a new password")
    p.add_argument("--password-only", action="store_true", help="only change the password")
    p.add_argument("--deactivate", action="store_true", help="stop this user logging in")
    sys.exit(asyncio.run(main(p.parse_args())))
