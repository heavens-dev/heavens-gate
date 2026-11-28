import asyncio
import datetime
from typing import Callable, Coroutine, Union

from icmplib import async_ping

from core.db.db_works import (Client, ClientFactory, NotificationRepository,
                              OrganizationFactory)
from core.db.enums import (ClientStatusChoices, NotificationKindChoices,
                           PeerStatusChoices, ProtocolType, SubscriptionType)
from core.db.model_serializer import (BasePeer, Organization, User,
                                      WireguardPeer, XrayPeer)
from core.logs import core_logger
from core.utils.date_utils import utcnow
from core.utils.peers_utils import disable_peers
from core.watchdog.object import CallableObject
from core.watchdog.observer import EventObserver
from core.wg.wg_work import WGHub
from core.xray.xray_worker import XrayWorker


class ConnectionEvents:
    def __init__(
            self,
            wghub: WGHub,
            xray: XrayWorker,
            listen_timer: int = 120,
            connected_only_listen_timer: int = 60,
            update_timer: int = 360
        ):
        self.listen_timer = listen_timer
        self.update_timer = update_timer
        self.connected_only_listen_timer = connected_only_listen_timer
        self.wghub = wghub
        self.xray = xray

        self.connected = EventObserver(required_types=[Client, BasePeer])
        """Decorated methods must have a `Client` and `BasePeer` argument"""
        self.disconnected = EventObserver(required_types=[Client, BasePeer])
        """Decorated methods must have a `Client` and `BasePeer` argument"""
        self.startup = EventObserver()

        self.clients: list[tuple[Client, list[Union[WireguardPeer, XrayPeer]]]] = [
            (client, client.get_all_peers(protocol_specific=True)) for client in ClientFactory.select_clients()
        ]
        """List of all `Client`s and their `ConnectionPeer`s"""

        self.__clients_lock = asyncio.Lock()
        """Internal lock that prevents updating `self.clients`
        during client connection checks"""

    async def __check_connection(self, client: Client, peer: BasePeer) -> bool:
        """
        Check the connection status of a peer and handle any necessary state changes.
        This method verifies the peer's connection status by checking timer expiration
        and testing connectivity based on the peer's protocol type. It will emit
        appropriate connection events when state changes are detected.

        Args:
            client (Client):
                The client instance associated with this connection check
            peer (BasePeer):
                The peer whose connection status needs to be verified

        Returns:
            bool: True if the peer is connected, False otherwise

        Notes:
            For WireGuard peers, a ping test is used to determine connectivity.
            For Xray peers, the internal xray service is queried for connection status.
            The method will automatically emit connect/disconnect events when the
            peer's status changes.
        """
        with core_logger.contextualize(peer_id=peer.peer_id):
            core_logger.debug("Checking peer...")

        if peer.type in (ProtocolType.WIREGUARD, ProtocolType.AMNEZIA_WIREGUARD):
            host = await async_ping(peer.shared_ips)
            if host.is_alive:
                if peer.status == PeerStatusChoices.STATUS_DISCONNECTED:
                    await self.emit_connect(client, peer)
                return True

            if peer.status == PeerStatusChoices.STATUS_CONNECTED:
                await self.emit_disconnect(client, peer)
            return False
        elif peer.type == ProtocolType.XRAY:
            if self.xray.is_connected(peer):
                if peer.status == PeerStatusChoices.STATUS_DISCONNECTED:
                    await self.emit_connect(client, peer)
                return True

            if peer.status == PeerStatusChoices.STATUS_CONNECTED:
                await self.emit_disconnect(client, peer)
            return False

    async def __listen_clients_task(self, listen_timer: int, connected_only: bool = False):
        while True:
            await self.run_check_connections(connected_only)

            with core_logger.contextualize(connected_only=connected_only):
                core_logger.debug(f"Event has finished its job. Sleeping for {listen_timer} seconds...")
            await asyncio.sleep(listen_timer)

    async def emit_connect(self, client: Client, peer: BasePeer):
        """Propagates connection event to handlers.
        Sets the time until which the connection can be active.

        Updates Client status to `ClientStatusChoices.STATUS_CONNECTED`
        and Peer status to `PeerStatusChoices.STATUS_DISCONNECTED`"""
        current_time = utcnow()
        client.set_peer_status(peer.peer_id, PeerStatusChoices.STATUS_CONNECTED)
        client.set_status(ClientStatusChoices.STATUS_CONNECTED)
        # avoid triggering connection event multiple times
        peer.status = PeerStatusChoices.STATUS_CONNECTED
        peer.last_connected_at = current_time
        await self.connected.trigger(client, peer)

    async def emit_disconnect(self, client: Client, peer: BasePeer):
        """Propagates disconnect event to handlers.

        Updates Client status to `ClientStatusChoices.STATUS_DISCONNECTED`
        and Peer status to `PeerStatusChoices.STATUS_DISCONNECTED`"""
        client.set_peer_status(peer.peer_id, PeerStatusChoices.STATUS_DISCONNECTED)
        # avoid triggering disconnection event multiple times
        peer.status = PeerStatusChoices.STATUS_DISCONNECTED
        if len(client.get_connected_peers()) == 0:
            client.set_status(ClientStatusChoices.STATUS_DISCONNECTED)
        await self.disconnected.trigger(client, peer)

    def update_client_peers(self, client: Client):
        index = next(
            (i for i, item in enumerate(self.clients)
             if str(item[0].userdata.user_id) == str(client.userdata.user_id)),
            None
        )

        if index is None:
            core_logger.warning(
                f"Client {client.userdata.user_id} is not tracked by the observer. "
                "Skipping peers update."
            )
            return

        self.clients[index] = (
            client, client.get_all_peers(protocol_specific=True)
        )

        core_logger.debug(f"Updated client {client.userdata.user_id} peers.")

    async def remove_client(self, user_id: Union[int, str]) -> None:
        """Removes a client from the tracked list.

        Must be called after the client is deleted from the database, otherwise
        the observer keeps checking its peers until the next clients list update.

        Args:
            user_id (Union[int, str]): ID of the client to remove.
        """
        async with self.__clients_lock:
            self.clients = [
                item for item in self.clients
                if str(item[0].userdata.user_id) != str(user_id)
            ]

        core_logger.debug(f"Removed client {user_id} from the observer.")

    def update_clients_list(self):
        """Updates the list of clients and their peers.
        """
        self.clients: list[tuple[Client, list[Union[WireguardPeer, XrayPeer]]]] = [
            (client, client.get_all_peers(protocol_specific=True)) for client in ClientFactory.select_clients()
        ]
        core_logger.debug("Clients list updated.")

    # dunno how to name this method better
    async def __update_clients_list_task(self):
        while True:
            async with self.__clients_lock:
                self.update_clients_list()
                core_logger.debug(f"Done updating clients list. Sleeping for {self.update_timer} sec")

            await asyncio.sleep(self.update_timer)

    async def listen_events(self):
        await self.startup.trigger()
        async with asyncio.TaskGroup() as group:
            group.create_task(self.__update_clients_list_task())
            group.create_task(self.__listen_clients_task(self.listen_timer))
            group.create_task(
                self.__listen_clients_task(
                    self.connected_only_listen_timer,
                    connected_only=True
                )
            )

    async def run_check_connections(self, connected_only: bool = False):
        """
        Run the client connection checking process independently.

        Args:
            connected_only (bool, optional): Whether to only check connected clients. Defaults to False.
        """
        async with self.__clients_lock:
            # looks cringy, but idk how to make it prettier
            # TODO: think about threading...
            async with asyncio.TaskGroup() as group:
                for client, peers in self.clients:
                    if client.userdata.status in [
                        ClientStatusChoices.STATUS_ACCOUNT_BLOCKED,
                        ClientStatusChoices.STATUS_EXPIRED]:
                        continue

                    for peer in peers:
                        if peer.status in [
                            PeerStatusChoices.STATUS_BLOCKED
                        ]:
                            continue

                        if connected_only:
                            if peer.status == PeerStatusChoices.STATUS_CONNECTED:
                                group.create_task(
                                    self.__check_connection(client, peer)
                                )
                            continue
                        group.create_task(
                            self.__check_connection(client, peer)
                        )
        with core_logger.contextualize(connected_only=connected_only):
            core_logger.debug("Created tasks for checking connections.")

    def listen_events_runner(self):
        return asyncio.run(self.listen_events())


class IntervalEvents:
    def __init__(
            self,
            wg_hub: WGHub,
            xray: XrayWorker,
            tick: datetime.timedelta = datetime.timedelta(seconds=60),
            reconcile_interval: datetime.timedelta = datetime.timedelta(minutes=5),
            warning_days: tuple[int, ...] = (3, 1),
            org_warning_days: tuple[int, ...] = (7, 3, 1),
            grace: datetime.timedelta = datetime.timedelta(hours=24),
        ):
        self.expire_date_warning_observer = EventObserver(required_types=[Client])
        """Observer triggers when a subscription expiry warning is due. Requires `Client` as an argument."""
        self.expire_date_block_observer = EventObserver(required_types=[Client])
        """Observer triggers if the expiration date has passed. Requires `Client` as an argument."""

        self.organization_expire_date_warning_observer = EventObserver(required_types=[User, Organization])
        """Observer triggers when an organization subscription expiry warning is due.
        Requires `User` and `Organization` as arguments."""
        self.organization_expire_date_block_observer = EventObserver(required_types=[User, Organization])
        """Observer triggers if the expiration date of an organization has passed. Requires `User` and `Organization` as arguments."""

        self.wg_hub = wg_hub
        self.xray = xray

        self.tick = tick # in seconds
        self.reconcile_interval = reconcile_interval # in minutes
        self.warning_days = warning_days
        self.org_warning_days = org_warning_days
        self.grace = grace

    async def interval_runner(
        self, func: Union[CallableObject, Callable, Coroutine], interval: datetime.timedelta, *args, **kwargs
    ):
        """
        Periodically executes a given function at specified intervals.
        Args:
            func (Union[CallableObject, Callable, Coroutine]): Function or coroutine to be executed periodically.
            interval (datetime.timedelta): Time interval between each execution.
        Example:
            >>> async def my_task():
            ...    print("Task executed")
            >>> await interval_runner(my_task, datetime.timedelta(seconds=10))
        """
        if not isinstance(func, CallableObject):
            func = CallableObject(callback=func)

        while True:
            await func.call(*args, **kwargs)
            core_logger.debug(f"Interval check for job {func.callback.__name__} done. Sleeping for {interval}.")
            await asyncio.sleep(interval.total_seconds())

    async def scheduled_runner(
        self,
        func: Union[CallableObject, Callable, Coroutine],
        run_at: datetime.time,
        *args, **kwargs
    ):
        """
        Asynchronously runs a scheduled function at a specified time every day.
        Args:
            func (Union[CallableObject, Callable, Coroutine]): The function or coroutine to be scheduled.
            run_at (datetime.time): The time at which the function should run each day.
        Raises:
            TypeError: If `func` is not an instance of CallableObject, Callable, or Coroutine.
        """
        if not isinstance(func, CallableObject):
            func = CallableObject(callback=func)

        while True:
            now = utcnow()
            next_run = datetime.datetime.combine(now.date(), run_at)

            if next_run < now:
                next_run += datetime.timedelta(days=1)

            core_logger.info(f"Scheduled job {func.callback.__name__}. Next run at {next_run}.")
            await asyncio.sleep((next_run - now).total_seconds())
            await func.call(*args, **kwargs)
            core_logger.info(f"Job {func.callback.__name__} done.")

    async def notifications_reconcile_tick(self):
        now = utcnow()
        horizon = now + datetime.timedelta(days=max(*self.warning_days, *self.org_warning_days)) + self.grace
        try:
            NotificationRepository.skip_overdue_notifications(now, self.grace)
            for client in ClientFactory.select_expiring_clients(horizon):
                userdata = client.userdata
                try:
                    if userdata.status in (ClientStatusChoices.STATUS_ACCOUNT_BLOCKED,
                                           ClientStatusChoices.STATUS_EXPIRED) \
                       or userdata.subscription_type == SubscriptionType.ENTERPRISE:
                        continue
                    expiry = userdata.subscription_expiry
                    if not isinstance(expiry, datetime.datetime):
                        continue
                    NotificationRepository.skip_stale_notifications(
                        userdata.user_id, expiry, (NotificationKindChoices.KIND_WARNING,)
                    )
                    days = tuple(d for d in self.warning_days if expiry - datetime.timedelta(days=d) > now)
                    NotificationRepository.plan_expiry_notifications(
                        NotificationKindChoices.KIND_WARNING, userdata.user_id, expiry, days
                    )
                except Exception:
                    core_logger.exception(f"reconcile failed for user {userdata.user_id}")
            for org in OrganizationFactory.select_expiring_organizations(horizon):
                expiry = org.orgdata.subscription_expiry
                try:
                    if not isinstance(expiry, datetime.datetime):
                        continue
                    for owner in org.get_owners(as_client=True):
                        org_kinds = (NotificationKindChoices.KIND_ORG_WARNING, NotificationKindChoices.KIND_ORG_BLOCK)
                        NotificationRepository.skip_stale_notifications(owner.userdata.user_id, expiry, org_kinds)
                        days = tuple(d for d in self.org_warning_days if expiry - datetime.timedelta(days=d) > now)
                        NotificationRepository.plan_expiry_notifications(
                            NotificationKindChoices.KIND_ORG_WARNING, owner.userdata.user_id, expiry, days
                        )
                        if expiry > now - self.grace:
                            NotificationRepository.plan_expiry_notifications(
                                NotificationKindChoices.KIND_ORG_BLOCK, owner.userdata.user_id, expiry, (0,)
                            )
                except Exception:
                    core_logger.exception(f"reconcile failed for organization {org.orgdata.org_id}")
        except Exception:
            core_logger.exception("notifications reconcile failed")

    async def expiry_block_tick(self):
        now = utcnow()
        try:
            for client in ClientFactory.select_expiring_clients(now):
                userdata = client.userdata
                try:
                    if userdata.status in (ClientStatusChoices.STATUS_ACCOUNT_BLOCKED,
                                           ClientStatusChoices.STATUS_EXPIRED):
                        continue
                    if userdata.subscription_type == SubscriptionType.ENTERPRISE:
                        continue
                    peers = client.get_all_peers(protocol_specific=True)
                    disable_peers(self.wg_hub, self.xray, peers, client=client)
                    client.set_status(ClientStatusChoices.STATUS_EXPIRED)
                    core_logger.info(f"Blocking user {userdata.name} due to expired account.")
                    await self.expire_date_block_observer.trigger(client)
                except Exception:
                    core_logger.exception(f"expiry block failed for user {userdata.user_id}")
            for org in OrganizationFactory.select_expiring_organizations(now):
                try:
                    members = org.get_members(as_client=True)
                    if any(m.userdata.status not in (ClientStatusChoices.STATUS_ACCOUNT_BLOCKED,
                                                     ClientStatusChoices.STATUS_EXPIRED) for m in members):
                        for member in members:
                            if member.userdata.status in (ClientStatusChoices.STATUS_ACCOUNT_BLOCKED,
                                                          ClientStatusChoices.STATUS_EXPIRED):
                                continue
                            try:
                                peers = member.get_all_peers(protocol_specific=True)
                                disable_peers(self.wg_hub, self.xray, peers, client=member)
                                member.set_status(ClientStatusChoices.STATUS_EXPIRED)
                            except Exception:
                                core_logger.exception(
                                    f"expiry block failed for user {member.userdata.user_id}")
                except Exception:
                    core_logger.exception(f"expiry block failed for organization {org.orgdata.org_id}")
        except Exception:
            core_logger.exception("expiry block tick failed")

    async def notifications_delivery_tick(self):
        now = utcnow()
        try:
            for row in NotificationRepository.select_due_notifications(now):
                try:
                    client = ClientFactory(user_id=row.subject_id).get_client()
                    if row.kind in (
                        NotificationKindChoices.KIND_ORG_WARNING,
                        NotificationKindChoices.KIND_ORG_BLOCK
                    ):
                        org = client.get_owned_org() if client is not None else None
                        if org is None \
                                or org.orgdata.subscription_expiry is None \
                                or org.orgdata.subscription_expiry.replace(microsecond=0) != row.expiry_date:
                            NotificationRepository.skip_notification(row)
                            continue
                        if not NotificationRepository.claim_notification(row):
                            continue
                        if row.kind == NotificationKindChoices.KIND_ORG_WARNING:
                            await self.organization_expire_date_warning_observer.trigger(
                                client.userdata, org.orgdata
                            )
                        else:
                            await self.organization_expire_date_block_observer.trigger(
                                client.userdata, org.orgdata
                            )
                        continue
                    if client is None \
                            or client.userdata.status in (ClientStatusChoices.STATUS_ACCOUNT_BLOCKED,
                                                          ClientStatusChoices.STATUS_EXPIRED) \
                            or client.userdata.subscription_type == SubscriptionType.ENTERPRISE \
                            or client.userdata.subscription_expiry is None \
                            or client.userdata.subscription_expiry.replace(microsecond=0) != row.expiry_date:
                        NotificationRepository.skip_notification(row)
                        continue
                    if NotificationRepository.claim_notification(row):
                        await self.expire_date_warning_observer.trigger(client)
                except Exception:
                    core_logger.exception(f"notification delivery failed for {row.kind}/{row.subject_id}")
        except Exception:
            core_logger.exception("notification delivery tick failed")

    async def prune_notification_rows(self):
        try:
            NotificationRepository.prune_notifications(utcnow() - datetime.timedelta(days=90))
        except Exception:
            core_logger.exception("notification rows pruning failed")

    async def run_checkers(self):
        async with asyncio.TaskGroup() as group:
            group.create_task(self.interval_runner(self.notifications_reconcile_tick, self.reconcile_interval))
            group.create_task(self.interval_runner(self.expiry_block_tick, self.tick))
            group.create_task(self.interval_runner(self.notifications_delivery_tick, self.tick))
            group.create_task(self.scheduled_runner(self.prune_notification_rows, datetime.time(3, 0)))
