"""Project ownership and membership CLI (issue #341): the administrator's way to
see and fix who owns and who may open a project, without raw SQL.

    python -m api.scripts.projects list [--orphans | --inactive-owner]
    python -m api.scripts.projects members --project ID
    python -m api.scripts.projects set-owner --project ID --email E
    python -m api.scripts.projects share --project ID --email E --role editor|reviewer|reader
    python -m api.scripts.projects unshare --project ID --email E

Run it like `api.scripts.users` (`docker compose run --rm api ...` locally,
`kubectl exec deploy/api -- ...` on the cluster). `set-owner` hands the project
to any active account; the previous owner, if any, becomes an editor.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Awaitable, Callable
from typing import NoReturn, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from api.application.members import MemberWork, MembershipService
from api.application.revisions import RevisionRunner
from api.core.db import get_sessionmaker
from api.core.settings import get_settings
from api.core.errors import ApiError
from api.domain.models import MEMBER_ROLES, User
from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.presentation.deps import get_revision_service, get_run_service

T = TypeVar("T")


def _fail(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def _service(session: AsyncSession) -> MembershipService:
    """As the API builds it: removing someone or lowering their role also
    cancels the work their new role may not do (`MemberWork`)."""
    settings = get_settings()
    runs = get_run_service(session, settings)
    revisions = get_revision_service(
        session, settings, RevisionRunner(get_sessionmaker(), settings), runs
    )
    return MembershipService(
        SqlAlchemyMemberRepository(session),
        SqlAlchemyProjectRepository(session),
        SqlAlchemyUserRepository(session),
        MemberWork(runs, revisions),
    )


async def _run(action: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async with get_sessionmaker()() as session:
        try:
            return await action(session)
        except ApiError as exc:
            _fail(exc.detail or exc.title)


async def _user(session: AsyncSession, email: str) -> User:
    user = await SqlAlchemyUserRepository(session).get_by_email(email)
    if user is None:
        _fail(f"no user with email {email!r}")
    return user


async def _list(*, orphans: bool, inactive_owner: bool) -> None:
    async def action(session: AsyncSession) -> None:
        rows = await SqlAlchemyMemberRepository(session).ownership()
        if orphans:
            rows = [row for row in rows if row.owner_email is None]
        if inactive_owner:
            rows = [row for row in rows if row.owner_email is not None and not row.owner_active]
        if not rows:
            print("no projects")
        for row in rows:
            status = "-" if row.owner_email is None else ("active" if row.owner_active else "inactive")
            print(f"{row.project_id}\t{row.owner_email or '-'}\t{status}\t{row.title}")

    await _run(action)


async def _members(project_id: uuid.UUID) -> None:
    async def action(session: AsyncSession) -> None:
        project, members = await _service(session).list(project_id)
        owner = (
            await SqlAlchemyUserRepository(session).get_by_id(project.owner_id)
            if project.owner_id is not None
            else None
        )
        print(f"owner\t{owner.email if owner else '-'}\t{owner.display_name if owner else '-'}")
        for member in members:
            state = "" if member.is_active else "\tinactive"
            print(f"{member.role.value}\t{member.email}\t{member.display_name}{state}")

    await _run(action)


async def _set_owner(project_id: uuid.UUID, email: str) -> None:
    async def action(session: AsyncSession) -> None:
        user = await _user(session, email)
        await _service(session).transfer(project_id, user, by=None, require_member=False)
        print(f"{email} now owns project {project_id}")

    await _run(action)


async def _share(project_id: uuid.UUID, email: str, role: str) -> None:
    async def action(session: AsyncSession) -> None:
        member = await _service(session).share(project_id, email=email, role=role, by=None)
        print(f"{member.email} is now {member.role.value} of project {project_id}")

    await _run(action)


async def _unshare(project_id: uuid.UUID, email: str) -> None:
    async def action(session: AsyncSession) -> None:
        user = await _user(session, email)
        await _service(session).remove(project_id, user.id, by=None)
        print(f"{email} is no longer a member of project {project_id}")

    await _run(action)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m api.scripts.projects",
        description="See and fix who owns and who may open AutoGenBook projects.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    listing = subparsers.add_parser("list", help="list live projects with their owners")
    only = listing.add_mutually_exclusive_group()
    only.add_argument("--orphans", action="store_true", help="only projects without an owner")
    only.add_argument(
        "--inactive-owner", action="store_true", help="only projects whose owner is deactivated"
    )

    members = subparsers.add_parser("members", help="show a project's owner and members")
    members.add_argument("--project", required=True, type=uuid.UUID)

    set_owner = subparsers.add_parser(
        "set-owner", help="hand a project to an account (the previous owner becomes an editor)"
    )
    set_owner.add_argument("--project", required=True, type=uuid.UUID)
    set_owner.add_argument("--email", required=True)

    share = subparsers.add_parser("share", help="give an account a role in a project")
    share.add_argument("--project", required=True, type=uuid.UUID)
    share.add_argument("--email", required=True)
    share.add_argument("--role", required=True, choices=[role.value for role in MEMBER_ROLES])

    unshare = subparsers.add_parser("unshare", help="remove an account from a project")
    unshare.add_argument("--project", required=True, type=uuid.UUID)
    unshare.add_argument("--email", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "list":
        asyncio.run(_list(orphans=args.orphans, inactive_owner=args.inactive_owner))
    elif args.command == "members":
        asyncio.run(_members(args.project))
    elif args.command == "set-owner":
        asyncio.run(_set_owner(args.project, args.email))
    elif args.command == "share":
        asyncio.run(_share(args.project, args.email, args.role))
    elif args.command == "unshare":
        asyncio.run(_unshare(args.project, args.email))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
