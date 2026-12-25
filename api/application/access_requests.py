"""People asking for an account from the public page (issue #355), and the administrators who
decide.

`submit` answers the same whatever it does - stores a new request, finds the address already
waiting, the address outside `ACCOUNT_EMAIL_DOMAINS`, an account with it, requests switched off
(`ACCESS_REQUESTS=off`), the trap field filled in, the sender's `ACCESS_REQUEST_MAX_PER_SOURCE`
waiting already, or `ACCESS_REQUEST_MAX_PENDING` kept (new or dismissed; a full table is logged) - so
the answer tells nobody who has an account or who asked. Nothing it receives is logged.

An approval creates the account and the one-time password link exactly as "create account" does:
the administrator hands the link over, which is also what keeps someone who typed another
person's address from getting in.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import uuid
from dataclasses import dataclass

from api.application.accounts import AccountService, IssuedLink
from api.core.errors import Conflict, NotFound
from api.core.settings import Settings
from api.domain.models import AccessRequest, AccessRequestStatus, User
from api.domain.ports import AccessRequestRepository, UserRepository


@dataclass(frozen=True)
class Approval:
    """What an approval did: the request, its account, and the link that sets its password -
    or no link when the address had an account by then (`account_existed`)."""

    request: AccessRequest
    user: User
    link: IssuedLink | None

    @property
    def account_existed(self) -> bool:
        return self.link is None


logger = logging.getLogger(__name__)


def source_key(address: str | None, secret: str) -> str:
    """Who sent a request, as far as caps need it: a keyed hash of the sender's IPv4 address or
    IPv6 /64 (one machine usually has a whole /64), never the address itself."""
    try:
        ip = ipaddress.ip_address((address or "").strip())
        network = str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)
    except ValueError:
        network = "unknown"
    key = hashlib.sha256(b"access-request-source:" + secret.encode()).digest()
    return hmac.new(key, network.encode(), hashlib.sha256).hexdigest()[:32]


def request_not_found(request_id: uuid.UUID) -> NotFound:
    return NotFound(f"access request {request_id} does not exist", code="access_request_not_found")


class AccessRequestService:
    def __init__(
        self,
        requests: AccessRequestRepository,
        users: UserRepository,
        accounts: AccountService,
        settings: Settings,
    ) -> None:
        self._requests = requests
        self._users = users
        self._accounts = accounts
        self._settings = settings

    # ------------------------------------------------------------- the public page
    async def submit(
        self, *, email: str, display_name: str, note: str | None, trap: str | None, source: str
    ) -> None:
        """Store a request if it should be; the caller answers the same either way. `email` is
        already normalised (trimmed, lower-cased), the texts already checked, `source` a
        `source_key`."""
        if (
            self._settings.access_requests != "on"
            or trap
            or not self._settings.account_email_domains.admits(email)
            or await self._users.get_by_email(email) is not None
        ):
            return
        outcome = await self._requests.add(
            email=email,
            display_name=display_name,
            note=note,
            source=source,
            max_kept=self._settings.access_request_max_pending,
            max_per_source=self._settings.access_request_max_per_source,
        )
        if outcome == "full":
            # Nothing of the request: only that the table is full, for whoever watches the logs.
            logger.warning(
                "access requests: %d are kept, nothing more is stored until some are deleted",
                self._settings.access_request_max_pending,
            )

    async def delete_all(self, statuses: set[AccessRequestStatus]) -> int:
        """Delete every new and/or dismissed request (a flood, or what was dealt with)."""
        return await self._requests.delete_all(statuses)

    # ------------------------------------------------------------- administrators
    async def list(self) -> list[AccessRequest]:
        return await self._requests.list()

    async def _decidable(self, request_id: uuid.UUID) -> AccessRequest:
        request = await self._requests.get_for_update(request_id)
        if request is None:
            raise request_not_found(request_id)
        return request

    async def approve(self, request_id: uuid.UUID, *, by: uuid.UUID) -> Approval:
        """Create the account and its password link (one commit with the decision). An address
        that has an account by then is approved with that account and no link."""
        request = await self._decidable(request_id)
        if request.status == AccessRequestStatus.approved:
            raise Conflict("this request was approved already", code="access_request_decided")
        existing = await self._users.get_by_email(request.email)
        if existing is not None:
            decided = await self._requests.decide(
                request.id, AccessRequestStatus.approved, by=by, user_id=existing.id
            )
            return Approval(request=decided, user=existing, link=None)
        user, link = await self._accounts.create(
            email=request.email, display_name=request.display_name, by=by, commit=False
        )
        decided = await self._requests.decide(request.id, AccessRequestStatus.approved, by=by, user_id=user.id)
        return Approval(request=decided, user=user, link=link)

    async def dismiss(self, request_id: uuid.UUID, *, by: uuid.UUID) -> AccessRequest:
        request = await self._decidable(request_id)
        if request.status != AccessRequestStatus.new:
            raise Conflict("this request was decided already", code="access_request_decided")
        return await self._requests.decide(request.id, AccessRequestStatus.dismissed, by=by)

    async def delete(self, request_id: uuid.UUID) -> None:
        """Remove a request for good - only one that never became an account (`new` or
        `dismissed`): an approved one is the record of where an account came from."""
        request = await self._decidable(request_id)
        if request.status == AccessRequestStatus.approved:
            raise Conflict("an approved request stays", code="access_request_approved")
        await self._requests.delete(request.id)
