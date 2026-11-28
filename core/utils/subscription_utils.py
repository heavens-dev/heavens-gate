import datetime
from typing import TYPE_CHECKING, Optional

from core.db.db_works import Client, OrganizationRepository
from core.db.enums import ClientStatusChoices
from core.logs import core_logger
from core.utils.date_utils import utcnow
from core.utils.peers_utils import enable_blocked_peers
from core.wg.wg_work import WGHub
from core.xray.xray_worker import XrayWorker

if TYPE_CHECKING:
    from core.watchdog.events import ConnectionEvents


def _get_new_expiry(
    current_expiry: Optional[datetime.datetime],
    time_to_add: datetime.timedelta,
    now: datetime.datetime
) -> datetime.datetime:
    if not isinstance(current_expiry, datetime.datetime) or current_expiry < now:
        current_expiry = now
    return current_expiry + time_to_add


def renew_client_subscription(
    client: Client,
    time_to_add: datetime.timedelta,
    *,
    wghub: WGHub,
    xray_worker: XrayWorker,
    connections_observer: Optional["ConnectionEvents"] = None,
    now: Optional[datetime.datetime] = None
) -> bool:
    """Extends the subscription of a client and restores the access revoked by an expiry.

    Peers disabled by the expiry check are enabled again, the watchdog is asked to
    refresh its view of them, and the status becomes `STATUS_ACTIVE` unless the
    client is tracked by the watchdog with a live connection state.

    Args:
        client (Client): Client to renew.
        time_to_add (datetime.timedelta): Time to add to the current expiry.
        wghub (WGHub): WireGuard hub to apply peer changes to.
        xray_worker (XrayWorker): Xray worker to apply peer changes and Remnawave updates to.
        connections_observer (Optional[ConnectionEvents]): Observer to refresh client peers in.
        now (Optional[datetime.datetime]): Current moment, used in tests.

    Returns:
        bool: False if the client is blocked by an admin or the new expiry could not be stored.
    """
    if client.userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED:
        core_logger.warning(
            f"Client {client.userdata.user_id} is blocked by an admin, subscription was not renewed."
        )
        return False

    now = now or utcnow()
    expiry = _get_new_expiry(client.userdata.subscription_expiry, time_to_add, now)

    if not client.set_subscription_expiry(expiry):
        core_logger.error(f"Couldn't update expire time for user {client.userdata.user_id}!")
        return False

    if xray_peers := client.get_xray_peers():
        for peer in xray_peers:
            xray_worker.update_peer(peer)

    if xray_worker.remnawave:
        xray_worker.remnawave_update_user(
            client.userdata,
            expire_at=expiry
        )

    enable_blocked_peers(wghub, xray_worker, client)

    if connections_observer is not None:
        connections_observer.update_client_peers(client)

    if client.userdata.status in (ClientStatusChoices.STATUS_CREATED, ClientStatusChoices.STATUS_EXPIRED):
        if not client.set_status(ClientStatusChoices.STATUS_ACTIVE):
            core_logger.error(f"Couldn't set active status for user {client.userdata.user_id}!")

    return True


def renew_organization_subscription(
    org: OrganizationRepository,
    time_to_add: datetime.timedelta,
    *,
    wghub: WGHub,
    xray_worker: XrayWorker,
    connections_observer: Optional["ConnectionEvents"] = None,
    now: Optional[datetime.datetime] = None
) -> bool:
    """Extends the subscription of an organization and restores the access of its members.

    Args:
        org (OrganizationRepository): Organization to renew.
        time_to_add (datetime.timedelta): Time to add to the current expiry.
        wghub (WGHub): WireGuard hub to apply peer changes to.
        xray_worker (XrayWorker): Xray worker to apply Remnawave updates to.
        connections_observer (Optional[ConnectionEvents]): Observer to refresh client peers in.
        now (Optional[datetime.datetime]): Current moment, used in tests.

    Returns:
        bool: False if the new expiry could not be stored.
    """
    now = now or utcnow()
    expiry = _get_new_expiry(org.orgdata.subscription_expiry, time_to_add, now)

    if not org.set_organization_expiry(expiry):
        core_logger.error(f"Couldn't update expire time for organization {org.orgdata.org_id}!")
        return False

    org.sync_subscription_to_members()
    org.set_status_to_members(ClientStatusChoices.STATUS_ACTIVE)

    for member in org.get_members(as_client=True):
        if member.userdata.status != ClientStatusChoices.STATUS_ACCOUNT_BLOCKED:
            enable_blocked_peers(wghub, xray_worker, member)

            if connections_observer is not None:
                connections_observer.update_client_peers(member)

        if xray_worker.remnawave:
            xray_worker.remnawave_update_user(
                member.userdata,
                expire_at=expiry
            )

    return True
