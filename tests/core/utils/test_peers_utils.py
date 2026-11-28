from core.db.db_works import Client, ClientFactory
from core.db.enums import PeerStatusChoices
from core.db.model_serializer import WireguardPeer
from core.utils.peers_utils import (disable_peers, enable_blocked_peers,
                                    enable_peers)
from core.wg.wg_work import WGHub


def create_client_with_peer(user_id: int, peer_data: WireguardPeer) -> tuple[Client, WireguardPeer]:
    client, _ = ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
    peer = client.add_wireguard_peer(**peer_data.model_dump(include={
        "shared_ips", "public_key", "private_key", "preshared_key"
    }))
    return client, peer


def test_enable_blocked_peers_restores_disabled_peer(db, wg_hub: WGHub, xray_worker,
                                                     default_peers: dict[str, WireguardPeer]):
    client, peer = create_client_with_peer(1, default_peers["iamuser_0"])
    disable_peers(wg_hub, xray_worker, [peer], client)

    assert wg_hub.wgconfig.get_peer_enabled(peer.public_key) is False
    assert client.get_wireguard_peers(is_amnezia=False)[0].status == PeerStatusChoices.STATUS_BLOCKED

    assert enable_blocked_peers(wg_hub, xray_worker, client) == 1

    assert wg_hub.wgconfig.get_peer_enabled(peer.public_key) is True
    assert client.get_wireguard_peers(is_amnezia=False)[0].status == PeerStatusChoices.STATUS_DISCONNECTED


def test_enable_blocked_peers_ignores_peers_that_are_not_blocked(db, wg_hub: WGHub, xray_worker,
                                                               default_peers: dict[str, WireguardPeer]):
    client, peer = create_client_with_peer(1, default_peers["iamuser_0"])

    assert enable_blocked_peers(wg_hub, xray_worker, client) == 0
    assert wg_hub.wgconfig.get_peer_enabled(peer.public_key) is True


def test_enable_blocked_peers_skips_peer_absent_from_config(db, wg_hub: WGHub, xray_worker,
                                                           default_peers: dict[str, WireguardPeer]):
    client, peer = create_client_with_peer(1, default_peers["otheruser_2"])
    client.set_peer_status(peer.peer_id, PeerStatusChoices.STATUS_BLOCKED)

    assert enable_blocked_peers(wg_hub, xray_worker, client) == 1

    assert peer.public_key not in wg_hub.wgconfig.peers
    assert client.get_wireguard_peers(is_amnezia=False)[0].status == PeerStatusChoices.STATUS_DISCONNECTED


def test_enable_peer_does_not_raise_for_absent_peer(wg_hub: WGHub, default_peers: dict[str, WireguardPeer]):
    wg_hub.enable_peer(default_peers["otheruser_2"])

    assert default_peers["otheruser_2"].public_key not in wg_hub.wgconfig.peers


def test_disable_peer_does_not_raise_for_absent_peer(wg_hub: WGHub, default_peers: dict[str, WireguardPeer]):
    wg_hub.disable_peer(default_peers["otheruser_2"])

    assert default_peers["otheruser_2"].public_key not in wg_hub.wgconfig.peers


def test_enable_peers_skips_absent_peer(wg_hub: WGHub, default_peers: dict[str, WireguardPeer]):
    wg_hub.disable_peers([default_peers["iamuser_0"]])
    wg_hub.enable_peers([default_peers["otheruser_2"], default_peers["iamuser_0"]])

    assert wg_hub.wgconfig.get_peer_enabled(default_peers["iamuser_0"].public_key) is True
    assert default_peers["otheruser_2"].public_key not in wg_hub.wgconfig.peers
