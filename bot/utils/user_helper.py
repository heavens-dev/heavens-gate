import datetime
from typing import Optional, Union

import humanize
from aiogram.types import BufferedInputFile
from pydantic import ValidationError

from config.loader import wireguard_server_config, xray_worker
from core.db.db_works import Client, ClientFactory
from core.db.enums import (ClientStatusChoices, PeerStatusChoices,
                           ProtocolType, SubscriptionType)
from core.db.model_serializer import WireguardPeer
from core.logs import bot_logger
from core.utils.date_utils import fmt_msk_date, fmt_msk_datetime, utcnow
from core.wg.wgconfig_helper import get_peer_config_str


def is_valid_user_id(user_id: Union[str, int]) -> bool:
    """Checks whether a value can be used as a user id.

    User ids are typically positive integers, but the core also supports
    manually-created "managed" users with negative ids (users regulated only
    by admins, e.g. organization members that are not real accounts).
    This validator accepts **both**.

    Args:
        user_id (Union[str, int]): Raw value to validate.

    Returns:
        bool: True if the value is a non-empty integer (optionally signed), False otherwise.
    """
    if isinstance(user_id, int):
        return True
    if not isinstance(user_id, str) or not user_id:
        return False
    return user_id.isdigit() or (user_id.startswith("-") and user_id[1:].isdigit())


# TODO: make this function accept ip addresses again
def get_client_by_id_or_ip(user_id: Union[str, int]) -> tuple[Optional[Client], Optional[str]]:
    """Tries to get client by it's id.

    Returns:
        tuple: `(Client, None)` if the user was found, `(None, "error_message")` otherwise"""
    try:
        client = ClientFactory(user_id=user_id).get_client()
    except ValidationError:
        client = None

    if client is None:
        return None, f"❌ Пользователь <code>{user_id}</code> не найден."
    return client, None

# TODO: make it async
def get_user_data_string(client: Client, is_admin: bool = False) -> list[str]:
    """Returns human-readable data about User. Recommended to use `parse_mode="HTML"`.

    Args:
        client (Client): `Client` object
        is_admin (bool): Whether to display information available to bot administrators

    Note:
        Telegram has a limit of 512 bytes for a single message, so text is separated into two parts:
        - Static user info (ID, registration date, etc.)
        - Peers info, client status and expiration date
    """
    peers = client.get_all_peers(protocol_specific=True)
    peers_str = ""
    org_str = ""
    has_xray_peers = any(peer.type == ProtocolType.XRAY for peer in peers)

    for peer in peers:
        if is_admin:
            peers_str += f"({peer.peer_id}) "
        match peer.type:
            case ProtocolType.WIREGUARD | ProtocolType.AMNEZIA_WIREGUARD:
                peers_str += "[Wireguard] " if peer.type == ProtocolType.WIREGUARD else "[Amnezia WG] "
                peers_str += f"{peer.name or peer.shared_ips}: {PeerStatusChoices.to_string(peer.status)} ({peer.shared_ips}) "
            case ProtocolType.XRAY:
                peers_str += f"[XRay] {peer.name or peer.flow}: {PeerStatusChoices.to_string(peer.status)} "
        peers_str += "\n"

    if client.userdata.subscription_type == SubscriptionType.ENTERPRISE:
        expire_time = "Доступ регулируется в соответствии с политикой организации"
    elif client.userdata.subscription_expiry:
        expire_time = f'До: {fmt_msk_date(client.userdata.subscription_expiry)}\n'
        if client.userdata.subscription_expiry > utcnow():
            expire_time += f'Осталось времени: {humanize.naturaldelta(client.userdata.subscription_expiry - utcnow(), months=False)}'
        else:
            expire_time += "❌ Время истекло"
    else:
        expire_time = "❌ Не оплачено"

    if client.userdata.subscription_type:
        subscription_type = SubscriptionType.to_string(client.userdata.subscription_type)
    else:
        subscription_type = "❌ Не оплачено"

    if xray_worker.remnawave:
        # TODO: make it async
        link = xray_worker.remnawave_get_subscription_link(client.userdata)
    elif has_xray_peers:
        link = xray_worker.get_subscription_link(client.userdata.vless_sub_token)
    else:
        link = "Нет доступных конфигураций!"

    if (org := client.is_org_member()) and is_admin:
        org_str = f"🏢 <b>Организация</b>: <code>{org.name}</code> (ID: <code>{org.org_id}</code>)"

    return [f"""ℹ️ <b>Информация об аккаунте</b>:
<b>ID</b>: <code>{client.userdata.user_id}</code>
📅 <b>Дата регистрации</b>: {fmt_msk_datetime(client.userdata.registered_at, "%d.%m.%Y в %H:%M (МСК)")}
{org_str}
""",
f"""<b>Текущий статус</b>: {ClientStatusChoices.to_string(client.userdata.status)}
🕓 <b>Статус оплаты</b>:
<blockquote>Подписка: {subscription_type}
{expire_time}</blockquote>

🌐 <b>Ссылка на подписку</b>:
{link}

🛜 <b>Пиры</b>:
Отображение временно недоступно в связи с миграцией на новый SDK.
Воспольузйся ссылкой выше, чтобы получить доступ к конфигурациям XRay.
"""]

def extend_users_subscription_time(client: Client, time_to_add: datetime.timedelta) -> bool:
    now = utcnow()

    if not isinstance(client.userdata.subscription_expiry, datetime.datetime) or client.userdata.subscription_expiry < now:
        client.userdata.subscription_expiry = now

    is_updated = client.set_subscription_expiry(client.userdata.subscription_expiry + time_to_add)

    if not is_updated:
        bot_logger.error(f"Couldn't update expire time for user {client.userdata.user_id}!")
        return False

    if xray_peers := client.get_xray_peers():
        for peer in xray_peers:
            xray_worker.update_peer(peer)

    if xray_worker.remnawave:
        xray_worker.remnawave_update_user(
            client.userdata,
            expire_at=client.userdata.subscription_expiry
        )

    return True

def get_peer_as_input_file(peer: WireguardPeer) -> BufferedInputFile:
    interface_args = {}
    if peer.is_amnezia:
        interface_args = {
            "Jc": peer.Jc,
            "Jmin": peer.Jmin,
            "Jmax": peer.Jmax,
            "Junk": wireguard_server_config.junk
        }

    return BufferedInputFile(
        file=bytes(get_peer_config_str(wireguard_server_config, peer, interface_args), encoding="utf-8"),
        filename=f"{peer.name or peer.peer_id}.conf"
    )
