import datetime
from datetime import timedelta

from core.db.db_works import Client, ClientFactory, OrganizationFactory
from core.db.enums import ClientStatusChoices, PeerStatusChoices
from core.db.model_serializer import WireguardPeer
from core.utils.date_utils import utcnow
from core.utils.peers_utils import disable_peers
from core.utils.subscription_utils import (renew_client_subscription,
                                           renew_organization_subscription)
from core.wg.wg_work import WGHub


class RecordingObserver:
    def __init__(self):
        self.clients: list[Client] = []

    def update_client_peers(self, client: Client) -> None:
        self.clients.append(client)


def create_client_with_blocked_peer(user_id: int, peer_data: WireguardPeer) -> tuple[Client, WireguardPeer]:
    client, _ = ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
    peer = client.add_wireguard_peer(**peer_data.model_dump(include={
        "shared_ips", "public_key", "private_key", "preshared_key"
    }))
    client = ClientFactory(user_id=user_id).get_client()
    return client, peer


def test_renew_expired_client_restores_access(db, wg_hub: WGHub, xray_worker,
                                             default_peers: dict[str, WireguardPeer]):
    now = utcnow()
    client, peer = create_client_with_blocked_peer(1, default_peers["iamuser_0"])
    client.set_subscription_expiry(now - timedelta(hours=1))
    client.set_status(ClientStatusChoices.STATUS_EXPIRED)
    disable_peers(wg_hub, xray_worker, [peer], client)
    observer = RecordingObserver()

    assert renew_client_subscription(
        client, timedelta(days=30),
        wghub=wg_hub, xray_worker=xray_worker, connections_observer=observer, now=now
    ) is True

    renewed = ClientFactory(user_id=1).get_client()
    assert renewed.userdata.status == ClientStatusChoices.STATUS_ACTIVE
    assert renewed.userdata.subscription_expiry == now + timedelta(days=30)
    assert wg_hub.wgconfig.get_peer_enabled(peer.public_key) is True
    assert renewed.get_wireguard_peers(is_amnezia=False)[0].status == PeerStatusChoices.STATUS_DISCONNECTED
    assert [c.userdata.user_id for c in observer.clients] == [renewed.userdata.user_id]


def test_renew_not_expired_client_keeps_existing_expiry(db, wg_hub: WGHub, xray_worker,
                                                       default_peers: dict[str, WireguardPeer]):
    now = utcnow()
    client, _ = create_client_with_blocked_peer(1, default_peers["iamuser_0"])
    expiry = now + timedelta(days=10)
    client.set_subscription_expiry(expiry)

    assert renew_client_subscription(client, timedelta(days=5), wghub=wg_hub,
                                     xray_worker=xray_worker, now=now) is True

    assert ClientFactory(user_id=1).get_client().userdata.subscription_expiry == expiry + timedelta(days=5)


def test_renew_refuses_admin_blocked_client(db, wg_hub: WGHub, xray_worker,
                                           default_peers: dict[str, WireguardPeer]):
    now = utcnow()
    client, peer = create_client_with_blocked_peer(1, default_peers["iamuser_0"])
    expiry = now - timedelta(hours=1)
    client.set_subscription_expiry(expiry)
    client.set_status(ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    disable_peers(wg_hub, xray_worker, [peer], client)
    observer = RecordingObserver()

    assert renew_client_subscription(
        client, timedelta(days=30),
        wghub=wg_hub, xray_worker=xray_worker, connections_observer=observer, now=now
    ) is False

    blocked = ClientFactory(user_id=1).get_client()
    assert blocked.userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED
    assert blocked.userdata.subscription_expiry == expiry
    assert wg_hub.wgconfig.get_peer_enabled(peer.public_key) is False
    assert observer.clients == []


def create_organization(owner_id: int, member_ids: tuple[int, ...], expiry: datetime.datetime):
    org = OrganizationFactory.create_organization("Org")
    org.set_organization_expiry(expiry)
    ClientFactory(user_id=owner_id).get_or_create_client(name=f"u{owner_id}")
    org.add_owner(owner_id)
    for user_id in member_ids:
        ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
        org.add_member(user_id)
    return org


def test_renew_organization_unlocks_members_and_keeps_bans(db, wg_hub: WGHub, xray_worker,
                                                          default_peers: dict[str, WireguardPeer]):
    now = utcnow()
    org = create_organization(1, (2, 3, 4), now - timedelta(hours=1))

    member, peer = create_client_with_blocked_peer(2, default_peers["iamuser_0"])
    member.set_status(ClientStatusChoices.STATUS_EXPIRED)
    disable_peers(wg_hub, xray_worker, [peer], member)

    banned, banned_peer = create_client_with_blocked_peer(3, default_peers["iamuser_1"])
    banned.set_status(ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    disable_peers(wg_hub, xray_worker, [banned_peer], banned)

    ClientFactory(user_id=4).get_client().set_status(ClientStatusChoices.STATUS_EXPIRED)

    observer = RecordingObserver()
    org = OrganizationFactory.get_by_id(org.orgdata.org_id)

    assert renew_organization_subscription(
        org, timedelta(days=30),
        wghub=wg_hub, xray_worker=xray_worker, connections_observer=observer, now=now
    ) is True

    assert OrganizationFactory.get_by_id(org.orgdata.org_id).orgdata.subscription_expiry == now + timedelta(days=30)
    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_ACTIVE
    assert ClientFactory(user_id=3).get_client().userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED
    assert ClientFactory(user_id=4).get_client().userdata.status == ClientStatusChoices.STATUS_ACTIVE
    assert wg_hub.wgconfig.get_peer_enabled(peer.public_key) is True
    assert wg_hub.wgconfig.get_peer_enabled(banned_peer.public_key) is False
    assert len(observer.clients) == 2


def test_renew_keeps_live_connection_state(db, wg_hub: WGHub, xray_worker,
                                           default_peers: dict[str, WireguardPeer]):
    now = utcnow()
    client, _ = create_client_with_blocked_peer(1, default_peers["iamuser_0"])
    client.set_subscription_expiry(now + timedelta(days=1))
    client.set_status(ClientStatusChoices.STATUS_CONNECTED)

    assert renew_client_subscription(client, timedelta(days=30), wghub=wg_hub,
                                     xray_worker=xray_worker, now=now) is True

    assert ClientFactory(user_id=1).get_client().userdata.status == ClientStatusChoices.STATUS_CONNECTED
