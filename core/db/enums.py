from enum import Enum, StrEnum
from typing import Type


class ClientStatusChoices(Enum):
    STATUS_CREATED = 0
    STATUS_ACTIVE = 1
    STATUS_ACCOUNT_BLOCKED = 2
    STATUS_EXPIRED = 3
    STATUS_CONNECTED = 4
    STATUS_DISCONNECTED = 5


    @staticmethod
    def to_string(status: Type["ClientStatusChoices"]) -> str:
        """Converts Enum to human-readable status."""
        match status:
            case status.STATUS_CREATED:
                return "Аккаунт создан"
            case status.STATUS_ACTIVE:
                return "Аккаунт активен"
            case status.STATUS_ACCOUNT_BLOCKED:
                return "Аккаунт заблокирован"
            case status.STATUS_EXPIRED:
                return "Подписка закончилась. Продли её, чтобы продолжить пользоваться Heaven's Gate."
            case status.STATUS_CONNECTED:
                return "Подключён к сети"
            case status.STATUS_DISCONNECTED:
                return "Отключён от сети"
            case _:
                return "Ты как сюда попал, дурной?"

class PeerStatusChoices(Enum):
    STATUS_DISCONNECTED = 0
    STATUS_CONNECTED = 1
    STATUS_BLOCKED = 3

    @staticmethod
    def to_string(status: Type["PeerStatusChoices"]) -> str:
        match status:
            case status.STATUS_DISCONNECTED:
                return "Отключён"
            case status.STATUS_CONNECTED:
                return "Подключён"
            case status.STATUS_BLOCKED:
                return "Заблокирован"
            case _:
                return "Что-то тут нечисто..."

    @staticmethod
    def xray_enabled(status: Type["PeerStatusChoices"]) -> bool:
        return status in [PeerStatusChoices.STATUS_CONNECTED, PeerStatusChoices.STATUS_DISCONNECTED]


class ProtocolType(StrEnum):
    WIREGUARD = "wg"
    AMNEZIA_WIREGUARD = "awg"
    XRAY = "xray"


class SubscriptionType(StrEnum):
    DEFAULT = "Default"
    CLEAR = "Clear"
    ENTERPRISE = "Enterprise"

    @staticmethod
    def to_string(subscription: Type["SubscriptionType"]) -> str:
        match subscription:
            case subscription.DEFAULT:
                return "⛅ Classic"
            case subscription.CLEAR:
                return "☀️ Clear"
            case subscription.ENTERPRISE:
                return "🏢 Enterprise"
            case _:
                return "Неизвестный тип подписки"

    @staticmethod
    def description(subscription: Type["SubscriptionType"]) -> str:
        match subscription:
            case subscription.DEFAULT:
                return "Классическая подписка. Даёт полный доступ к сервису Heaven's Gate и иностранным VPN серверам.\n" \
                "Включает в себя возможность пользоваться тремя пирами Wireguard и одной конфигурацией XRay."
            case subscription.CLEAR:
                return "Подписка, включающая в себя конфигурацию XRay с обходом белых списков и раздельным туннелированием, а также весь функционал классической подписки.\n" \
                "⚠️ На конфигурации, созданные для этой подписки может быть установлен лимит по скорости и трафику."
            case _:
                return "Нет описания для этого типа подписки."


class NotificationStatusChoices(StrEnum):
    STATUS_PENDING = "pending"
    STATUS_SENT = "sent"
    STATUS_SKIPPED = "skipped"


class NotificationKindChoices(StrEnum):
    KIND_WARNING = "warning"
    KIND_ORG_WARNING = "org_warning"
    KIND_ORG_BLOCK = "org_block"
