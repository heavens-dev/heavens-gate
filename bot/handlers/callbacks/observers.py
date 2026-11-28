import asyncio

import humanize
from aiogram import Router
from aiogram.exceptions import (TelegramBadRequest, TelegramForbiddenError,
                                TelegramRetryAfter)

from config.loader import bot_instance, connections_observer, interval_observer
from core.db.db_works import Client
from core.db.enums import SubscriptionType
from core.db.model_serializer import BasePeer, Organization, User
from core.logs import bot_logger
from core.utils.date_utils import fmt_msk_datetime, utcnow

router = Router(name="observers")


async def send_expiry_notification(user_id: int, text: str) -> None:
    try:
        await bot_instance.send_message(user_id, text)
    except TelegramForbiddenError:
        bot_logger.warning(f"User {user_id} blocked the bot, expiry notification was not delivered.")
    except TelegramBadRequest as e:
        if "chat not found" in str(e).lower():
            bot_logger.warning(f"Chat {user_id} not found, expiry notification was not delivered.")
        else:
            raise
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after)
        await bot_instance.send_message(user_id, text)


@connections_observer.startup()
async def on_connections_observer_startup():
    bot_logger.info("Observer is running!")

@connections_observer.connected()
async def on_connected(client: Client, peer: BasePeer):
    with bot_logger.contextualize(client=client, peer=peer):
        bot_logger.info("Client connected")

@connections_observer.disconnected()
async def on_disconnected(client: Client, peer: BasePeer):
    with bot_logger.contextualize(client=client, peer=peer):
        bot_logger.info("Client disconnected")

@interval_observer.expire_date_warning_observer()
async def warn_user_expire_date(client: Client):
    if client.userdata.subscription_type == SubscriptionType.ENTERPRISE:
        return
    remaining_str = humanize.naturaldelta(client.userdata.subscription_expiry - utcnow())
    text = (f"⚠️ Твоя подписка истекает через {remaining_str} "
            f"({fmt_msk_datetime(client.userdata.subscription_expiry)} по МСК). "
            "Свяжись с администрацией для продления доступа.")
    await send_expiry_notification(client.userdata.user_id, text)

@interval_observer.expire_date_block_observer()
async def block_user_expire_date(client: Client):
    if client.userdata.subscription_type == SubscriptionType.ENTERPRISE:
        return
    text = ("❌ Твой аккаунт заблокирован из-за истечения оплаченного времени. "
            "Если ты хочешь продлить доступ, свяжись с нами.")
    await send_expiry_notification(client.userdata.user_id, text)

@interval_observer.organization_expire_date_warning_observer()
async def warn_organization_expire_date(user: User, org: Organization):
    remaining_str = humanize.naturaldelta(org.subscription_expiry - utcnow())
    text = (f'⚠️ Время действия подписки организации "{org.name}" истекает через {remaining_str} '
            f'({fmt_msk_datetime(org.subscription_expiry)} по МСК). '
            'Свяжитесь с администрацией или ответственными лицами вашей организации для продления подписки.\n\n'
            '(<b>вы получаете это сообщение, так как являетесь владельцем или ответственным лицом организации в сервисе</b>)')
    await send_expiry_notification(user.user_id, text)

@interval_observer.organization_expire_date_block_observer()
async def block_organization_expire_date(user: User, org: Organization):
    text = (f'❌ Время действия подписки организации "{org.name}" истекло. '
            'Все пользователи организации были заблокированы и более не могут использовать сервис без продления.\n\n'
            '(<b>вы получаете это сообщение, так как являетесь владельцем или ответственным лицом организации в сервисе</b>)')
    await send_expiry_notification(user.user_id, text)
