from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import default_state
from aiogram.types import CallbackQuery
from aiogram.utils.media_group import MediaGroupBuilder

from bot.handlers.keyboards import (build_org_actions_keyboard,
                                    build_org_extend_time_keyboard,
                                    build_peer_configs_keyboard,
                                    build_protocols_keyboard,
                                    build_reply_to_message_keyboard,
                                    build_reply_to_org_message_keyboard,
                                    build_subscription_type_keyboard,
                                    build_user_actions_keyboard,
                                    cancel_keyboard, extend_time_keyboard,
                                    preview_keyboard)
from bot.utils.callback_data import (BroadcastCallbackData, GetOrgCallbackData,
                                     GetUserCallbackData,
                                     OrgActionsCallbackData, OrgActionsEnum,
                                     OrgMemberSelectionCallbackData,
                                     OrgTimeExtenderCallbackData,
                                     PeerCallbackData, PreviewCallbackData,
                                     ProtocolChoiceCallbackData,
                                     SubscriptionChoiceCallbackData,
                                     TimeExtenderCallbackData,
                                     UserActionsCallbackData, UserActionsEnum,
                                     YesOrNoEnum)
from bot.utils.delete_user import delete_preview_text, purge_client
from bot.utils.enums.broadcast import BroadcastEnum
from bot.utils.orgs_helper import (build_organization_info,
                                   extend_organization_subscription_time)
from bot.utils.pagination.orgs_inline_paginator import \
    OrgMembersInlineKeyboardPaginator
from bot.utils.states import (AddPeerStates, AddUserStates, BroadcastStates,
                              ContactAdminStates, DeleteUserStates,
                              ExtendTimeStates, OrgAddMemberStates,
                              OrgAddOwnerStates, OrgContactAdminsStates,
                              OrgContactOrgStates, OrgExtendSubStates,
                              OrgRemoveMemberStates, OrgRemoveOwnerStates,
                              PreviewMessageStates, RenamePeerStates,
                              WhisperStates)
from bot.utils.user_helper import (extend_users_subscription_time,
                                   get_peer_as_input_file,
                                   get_user_data_string)
from config.loader import (bot_cfg, connections_observer, ip_queue, wghub,
                           xray_worker)
from core.db.db_works import Client, ClientFactory, OrganizationFactory
from core.db.enums import ClientStatusChoices, ProtocolType, SubscriptionType
from core.logs import bot_logger
from core.utils.date_utils import (MSK_DATETIME_SECONDS_FORMAT,
                                   fmt_msk_datetime, parse_time, utcnow)
from core.utils.peers_utils import disable_peers, enable_peers
from core.xray.remnawave_enums import remnawave_squads_list

router = Router(name="callbacks")


@router.callback_query(F.data == "cancel_action")
async def cancel_action_callback(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.clear()
    await callback.message.delete()
    await callback.message.answer("❌ Действие отменено.")

@router.callback_query(PeerCallbackData.filter(), default_state)
async def select_peer_callback(callback: CallbackQuery, callback_data: PeerCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback_data.user_id).get_client()

    media_group = MediaGroupBuilder()
    xray_strings = ""

    await state.clear()
    await callback.message.delete()
    await callback.answer()

    if callback_data.peer_id != -1:
        peers = [ClientFactory.get_peer_by_id(callback_data.peer_id, protocol_specific=True)]
    else:
        peers = client.get_all_peers(protocol_specific=True)

    for peer in peers:
        match peer.type:
            case ProtocolType.WIREGUARD | ProtocolType.AMNEZIA_WIREGUARD:
                media_group.add_document(
                    media=get_peer_as_input_file(peer)
                )
            case ProtocolType.XRAY:
                xray_strings += "<code>" + xray_worker.get_connection_string(peer) + "</code>\n\n"
            case _:
                bot_logger.warning(f"Unknown protocol type: {peer.type}. Skipping.")
                continue

    if built_media := media_group.build():
        await callback.bot.send_media_group(callback.from_user.id, media=built_media)
    if xray_strings:
        await callback.message.answer("🔗 Ссылки на конфиги XRay (можно скопировать, нажав):\n" + xray_strings)

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.BAN_USER)
)
async def ban_user_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    peers = client.get_all_peers(protocol_specific=True)
    client.set_status(ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    disable_peers(wghub, xray_worker, peers, client)

    await callback.answer(f"✅ Пользователь {client.userdata.name} заблокирован.")
    # see docstring in get_user_data_string for more info
    await callback.message.edit_text(
        # callback_data.is_admin is probably always True here, but just in case
        text=get_user_data_string(client, is_admin=callback_data.is_admin)[1],
        reply_markup=build_user_actions_keyboard(client, is_admin=callback_data.is_admin)
    )

    with bot_logger.contextualize(client=client):
        bot_logger.info("User was manually banned.")

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.PARDON_USER)
)
async def pardon_user_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    peers = client.get_all_peers(protocol_specific=True)
    client.set_status(ClientStatusChoices.STATUS_CREATED)
    enable_peers(wghub, xray_worker, peers, client)

    await callback.answer(f"✅ Пользователь {client.userdata.name} разблокирован.")
    # see docstring in get_user_data_string for more info
    await callback.message.edit_text(
        # callback_data.is_admin is probably always True here, but just in case
        text=get_user_data_string(client, is_admin=callback_data.is_admin)[1],
        reply_markup=build_user_actions_keyboard(client, is_admin=callback_data.is_admin)
    )

    with bot_logger.contextualize(client=client):
        bot_logger.info("User was manually pardoned.")

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.GET_CONFIGS)
)
async def get_user_configs_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    peers = ClientFactory(user_id=callback_data.user_id).get_client().get_all_peers()

    await callback.answer()
    if peers:
        builder = build_peer_configs_keyboard(callback_data.user_id, peers)
        await callback.message.answer(
            text="Выбери конфиг, который ты хочешь получить из клавиатуры: ",
            reply_markup=builder
        )
    else:
        await callback.message.answer(
            text="❌ У этого пользователя нет доступных пиров."
        )

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.UPDATE_DATA)
)
async def update_user_message_data(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    await callback.answer(f"Данные пользователя {client.userdata.name} обновлены.")
    with suppress(TelegramBadRequest):
        await callback.message.edit_text(
            # see docstring in get_user_data_string for more info
            text=get_user_data_string(client, is_admin=callback_data.is_admin)[1],
            reply_markup=build_user_actions_keyboard(client, is_admin=callback_data.is_admin)
        )

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.ADD_PEER)
)
async def add_peer_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback_data.user_id).get_client()

    keyboard = build_protocols_keyboard()
    keyboard.inline_keyboard.append(cancel_keyboard().inline_keyboard[0])

    await callback.message.answer("ℹ️ Выбери протокол", reply_markup=keyboard)

    await state.set_state(AddPeerStates.select_protocol)
    await state.set_data({
        "user_id": client.userdata.user_id,
    })

    await callback.answer()

@router.callback_query(PreviewCallbackData.filter(), PreviewMessageStates.preview)
async def preview_message_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    await callback.answer()
    await callback.message.delete()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.answer("❌ Отправка отменена")
        return

    # ? message_data = {message="<message_to_broadcast>", user_ids=[<telegram_ids>, ...]}
    message_data = await state.get_data()
    await state.clear()

    msg = "📨 <b>Сообщение от администрации</b>:\n\n" \
          if len(message_data["user_ids"]) <= 1 \
          else "✉️ <b>Рассылка от администрации</b>:\n\n"

    for tg_id in message_data["user_ids"]:
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(tg_id, msg + message_data["message"])

    await callback.message.answer("✅ Сообщение отправлено!")

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.CHANGE_PEER_NAME)
)
async def change_peer_name_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback.from_user.id).get_client()
    keyboard = build_peer_configs_keyboard(client.userdata.user_id, client.get_all_peers(), display_all=False)
    keyboard.inline_keyboard.append(cancel_keyboard().inline_keyboard[0])
    await callback.answer()
    await callback.message.answer(
        text="Выбери конфиг, который хочешь переименовать:",
        reply_markup=keyboard
    )
    await state.set_state(RenamePeerStates.peer_selection)

@router.callback_query(PeerCallbackData.filter(), RenamePeerStates.peer_selection)
async def change_peer_name_entering_callback(callback: CallbackQuery, callback_data: PeerCallbackData, state: FSMContext):
    await callback.answer()
    await callback.message.edit_text("🔤 Введи новое имя для конфига (или <code>отмена</code>, если передумал):")
    await callback.message.edit_reply_markup(reply_markup=cancel_keyboard())
    await state.set_state(RenamePeerStates.name_entering)
    await state.set_data({"tg_id": callback_data.user_id, "peer_id": callback_data.peer_id})

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.EXTEND_SUBSCRIPTION_TIME)
)
async def extend_subscription_time_dialog_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    keyboard = extend_time_keyboard(client.userdata.user_id)
    keyboard.inline_keyboard.append(cancel_keyboard().inline_keyboard[0])
    await callback.answer()
    await callback.message.answer("🕒 На сколько продлить подписку?", reply_markup=keyboard)

@router.callback_query(
    TimeExtenderCallbackData.filter(F.extend_for != "custom")
)
async def extend_subscription_time_callback(callback: CallbackQuery, callback_data: TimeExtenderCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    time_to_add = parse_time(callback_data.extend_for)

    if not time_to_add:
        bot_logger.warning(f"Invalid time format, couldn't parse: {callback_data.extend_for}")
        await callback.answer(f"❌ Неправильный формат времени: {callback_data.extend_for}")
        return

    if client.userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED:
        await callback.answer(
            f"❌ Невозможно продлить подписку для заблокированного пользователя {client.userdata.name}. Разблокируй его сначала."
        )
        return

    if extend_users_subscription_time(client, time_to_add):
        until = fmt_msk_datetime(client.userdata.subscription_expiry, MSK_DATETIME_SECONDS_FORMAT)
        await callback.answer(f"✅ Подписка продлена до {until} (+{callback_data.extend_for})")
    else:
        await callback.answer(f"❓ Что-то пошло не так во время операции. Проверь логи.")

@router.callback_query(
    TimeExtenderCallbackData.filter(F.extend_for == "custom")
)
async def extend_usage_time_custom(callback: CallbackQuery, callback_data: TimeExtenderCallbackData, state: FSMContext):
    await callback.answer()
    await callback.message.edit_text(
        f"📅 Введи время, на которое ты хочешь продлить доступ в формате "
        "<code>число</code> + <code>(d -- дни, w -- недели, M -- месяцы, Y -- годы)</code>: "
    )
    await callback.message.edit_reply_markup(reply_markup=cancel_keyboard())
    await state.set_data({"user_id": callback_data.user_id, "extend_for": callback_data.extend_for})
    await state.set_state(ExtendTimeStates.time_entering)

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.CONTACT_ADMIN)
)
async def contact_admin_callback(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await callback.message.answer("✏️ Напиши сообщение, которое хочешь отправить администраторам"
                                  " (или <code>отмена</code>, если передумал):", reply_markup=cancel_keyboard())
    await state.set_state(ContactAdminStates.message_entering)

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.WHISPER_USER)
)
async def whisper_user_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData, state: FSMContext):
    await callback.answer()
    await state.set_data({"user_id": callback_data.user_id})
    await state.set_state(WhisperStates.message_entering)
    await callback.message.answer("✏️ Введи сообщение:", reply_markup=cancel_keyboard())

@router.callback_query(GetUserCallbackData.filter())
async def get_user_callback(callback: CallbackQuery, callback_data: GetUserCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    await callback.answer()
    user_data = get_user_data_string(client, is_admin=True)
    await callback.message.answer(f"Пользователь: {client.userdata.name}\n" + user_data[0])
    await callback.message.answer(
        user_data[1],
        reply_markup=build_user_actions_keyboard(client, is_admin=True)
    )

@router.callback_query(ProtocolChoiceCallbackData.filter())
async def protocol_choice_callback(
    callback: CallbackQuery,
    callback_data: ProtocolChoiceCallbackData,
    state: FSMContext):

    data = await state.get_data()

    if data.get("user_id", None) is None:
        await callback.message.edit_text("❌ Ты начал процедуру добавления пира не с команды /add_peer или кнопки.")
        await callback.message.delete_reply_markup()
        await state.clear()
        return

    await callback.message.edit_text(
        "Введи количество пиров, которое ты хочешь добавить (или <code>отмена</code>, если передумал):"
    )
    await callback.message.edit_reply_markup(reply_markup=cancel_keyboard())

    await state.set_state(AddPeerStates.select_amount)
    await state.update_data(protocol=callback_data.protocol)

    await callback.answer()

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.CHANGE_SUBSCRIPTION)
)
async def change_subscription_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    keyboard = build_subscription_type_keyboard(callback_data.user_id)
    keyboard.inline_keyboard.append(cancel_keyboard().inline_keyboard[0])
    await callback.answer()
    await callback.message.answer("👑 Выбери тип подписки для клиента", reply_markup=keyboard)

@router.callback_query(SubscriptionChoiceCallbackData.filter())
async def subscription_choice_callback(callback: CallbackQuery, callback_data: SubscriptionChoiceCallbackData):
    client = ClientFactory(user_id=callback_data.user_id).get_client()
    if client.set_subscription_type(callback_data.subscription):
        # ? setting subscription type does not contradict with ACCOUNT_BLOCKED status
        # ? so we don't check for it here,
        # ? but we do check for it when extending subscription time
        if xray_worker.remnawave \
        and not xray_worker.remnawave_update_user(
            client.userdata,
            # TODO: include Canary
            active_internal_squads=remnawave_squads_list(client.userdata.subscription_type)
        ):
            await callback.answer("⚠️ Тип подписки изменён, но синхронизация Remnawave не удалась. Проверь логи.")
            return
        await callback.answer(f"✅ Тип подписки изменён на {callback_data.subscription.name}.")
    else:
        await callback.answer(f"❓ Что-то пошло не так во время операции. Проверь логи.")

@router.callback_query(
    UserActionsCallbackData.filter(F.action == UserActionsEnum.REGEN_SUBSCRIPTION_TOKEN)
)
async def regen_subscription_token_callback(callback: CallbackQuery, callback_data: UserActionsCallbackData):
    await callback.answer(f"Эта функция пока не реализована (это временно).")

@router.callback_query(PreviewCallbackData.filter(), AddUserStates.preview_entering)
async def add_user_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    user_id = data["user_id"]
    name = data["name"]

    await callback.answer()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.answer("❌ Создание пользователя отменено.")
        return

    client, created = ClientFactory(user_id=user_id).get_or_create_client(name=name)

    await callback.message.delete()

    if created:
        await callback.message.answer(f"✅ Пользователь <code>{client.userdata.name}:{client.userdata.user_id}</code> создан.")
        bot_logger.warning(f"User {client.userdata.name}:{client.userdata.user_id} manually created by admin {callback.from_user.id}.")

        xray_worker.remnawave_create_user(client.userdata)
    else:
        await callback.message.answer(f"ℹ️ Пользователь <code>{client.userdata.name}:{client.userdata.user_id}</code> уже существует.")

@router.callback_query(
    PreviewCallbackData.filter(),
    DeleteUserStates.confirm,
    F.from_user.id.in_(bot_cfg.admins)
)
async def delete_user_confirm_callback(
    callback: CallbackQuery,
    callback_data: PreviewCallbackData,
    state: FSMContext
):
    await callback.answer()

    user_id = (await state.get_data()).get("user_id")
    if user_id is None:
        await state.clear()
        await callback.message.edit_text("⌛ Сессия подтверждения устарела. Начни заново с /delete_user.")
        return

    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await state.clear()
        await callback.message.edit_text("❌ Удаление отменено.")
        return

    client = ClientFactory(user_id=user_id).get_client()
    if not client:
        await state.clear()
        await callback.message.edit_text("❌ Пользователь не найден или уже удалён.")
        return

    expiry = client.userdata.subscription_expiry
    if expiry and expiry > utcnow():
        await state.set_state(DeleteUserStates.confirm_active)
        # ! edit the same message: a new one would leave the first preview with live buttons
        await callback.message.edit_text(
            delete_preview_text(client, warning=True),
            reply_markup=preview_keyboard()
        )
        return

    await finalize_delete_user(callback, state, client)

@router.callback_query(
    PreviewCallbackData.filter(),
    DeleteUserStates.confirm_active,
    F.from_user.id.in_(bot_cfg.admins)
)
async def delete_user_confirm_active_callback(
    callback: CallbackQuery,
    callback_data: PreviewCallbackData,
    state: FSMContext
):
    await callback.answer()

    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await state.clear()
        await callback.message.edit_text("❌ Удаление отменено.")
        return

    user_id = (await state.get_data()).get("user_id")
    client = ClientFactory(user_id=user_id).get_client() if user_id is not None else None
    if not client:
        await state.clear()
        await callback.message.edit_text("❌ Пользователь не найден или уже удалён.")
        return

    await finalize_delete_user(callback, state, client)

async def finalize_delete_user(
    callback: CallbackQuery,
    state: FSMContext,
    client: Client,
):
    name = client.userdata.name
    user_id = client.userdata.user_id
    await state.clear()

    if not await purge_client(
        client,
        wghub=wghub,
        xray_worker=xray_worker,
        ip_queue=ip_queue,
        connections_observer=connections_observer
    ):
        await callback.message.edit_text("❌ Не удалось удалить пользователя. Проверь логи ядра.")
        return

    with suppress(TelegramForbiddenError, TelegramBadRequest):
        await callback.bot.send_message(
            user_id,
            "🗑 <b>Твой аккаунт был удалён администрацией.</b> Если ты захочешь использовать сервис, "
            "тебе необходимо будет ввести /start для создания нового аккаунта."
        )

    await callback.message.edit_text(f"✅ Пользователь <code>{name}</code> удалён.")
    with bot_logger.contextualize(deleted_user_id=user_id, admin_id=callback.from_user.id):
        bot_logger.info("User was deleted by admin.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.ADD_MEMBER)
)
async def add_org_member_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    clients = [
        client for client in ClientFactory.select_clients()
        if not org.is_user_member(client.userdata.user_id)
    ]

    if not clients:
        await callback.answer("❌ Нет пользователей, которых можно добавить в организацию.")
        return

    paginator = OrgMembersInlineKeyboardPaginator(
        clients,
        router,
        chat_id=callback.message.chat.id,
        org_id=callback_data.org_id,
        action=OrgActionsEnum.ADD_MEMBER,
        is_admin=callback_data.is_admin,
        callback_prefix="org_add_member_",
        allow_manual_input=True
    )

    await callback.answer()
    await callback.message.answer(
        "👤 Выбери пользователя, которого нужно добавить в организацию:",
        reply_markup=paginator.markup
    )

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.ADD_MEMBER_MANUAL)
)
async def add_org_member_manual_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        f"🆔 Введи ID пользователя, которого необходимо добавить в организацию",
        reply_markup=cancel_keyboard()
    )
    await state.update_data(org_id=callback_data.org_id)
    await state.set_state(OrgAddMemberStates.member_id_entering)

    await callback.answer()

@router.callback_query(
    OrgMemberSelectionCallbackData.filter(F.action == OrgActionsEnum.ADD_MEMBER)
)
async def select_org_member_to_add_callback(callback: CallbackQuery, callback_data: OrgMemberSelectionCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback_data.member_id).get_client()

    if not client:
        await callback.answer("❌ Пользователь не найден.")
        return

    await callback.answer()
    await state.set_data({
        "org_id": callback_data.org_id,
        "member_id": client.userdata.user_id
    })
    await state.set_state(OrgAddMemberStates.confirm)
    await callback.message.answer(
        f"⚠️ <b>Подтверди добавление пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) в организацию.</b>",
        reply_markup=preview_keyboard()
    )

@router.callback_query(PreviewCallbackData.filter(), OrgAddMemberStates.confirm)
async def org_add_member_confirm_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    member_id: int = data["member_id"]
    org_id: int = data["org_id"]

    await callback.answer()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.answer("❌ Добавление пользователя в организацию отменено.")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await callback.message.answer("❌ Организация не найдена.")
        return

    if org.add_member(member_id):
        client = ClientFactory(user_id=member_id).get_client()
        client.set_subscription_type(SubscriptionType.ENTERPRISE)
        client.set_subscription_expiry(org.orgdata.subscription_expiry)

        if xray_worker.remnawave:
            xray_worker.remnawave_update_user(
                client.userdata,
                expire_at=org.orgdata.subscription_expiry
            )

        await callback.message.answer(f"✅ Пользователь с ID {member_id} был добавлен в организацию <code>{org.orgdata.name}</code>.")
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(
                chat_id=member_id,
                text=f"ℹ️ Вы были добавлены в организацию <code>{org.orgdata.name}</code>. "
                "Подписка и доступ к сервисам будут предоставлены в соответствии с политикой вашей организации.\n\n"
                "Если вы считаете, что это произошло по ошибке, пожалуйста, свяжитесь с администрацией."
            )
        bot_logger.info(f"User (ID: {member_id}) was added to organization {org.orgdata.name} (ID: {org.orgdata.org_id}) by admin {callback.from_user.id}.")
    else:
        await callback.message.answer(f"❌ Не удалось добавить пользователя в организацию. Возможно, он уже является членом организации.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.REMOVE_MEMBER)
)
async def remove_org_member_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    members = org.get_members(as_client=True)

    if not members:
        await callback.answer("❌ В организации нет участников.")
        return

    paginator = OrgMembersInlineKeyboardPaginator(
        members,
        router,
        chat_id=callback.message.chat.id,
        org_id=callback_data.org_id,
        action=OrgActionsEnum.REMOVE_MEMBER,
        is_admin=callback_data.is_admin,
        callback_prefix="org_remove_member_",
        allow_manual_input=True
    )

    await callback.answer()
    await callback.message.answer(
        "🗑 Выбери пользователя, которого нужно удалить из организации:",
        reply_markup=paginator.markup
    )

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.REMOVE_MEMBER_MANUAL)
)
async def remove_org_member_manual_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        f"🆔 Введи ID пользователя, которого необходимо удалить из организации",
        reply_markup=cancel_keyboard()
    )
    await state.update_data(org_id=callback_data.org_id)
    await state.set_state(OrgRemoveMemberStates.member_id_entering)

    await callback.answer()

@router.callback_query(
    OrgMemberSelectionCallbackData.filter(F.action == OrgActionsEnum.REMOVE_MEMBER)
)
async def select_org_member_to_remove_callback(callback: CallbackQuery, callback_data: OrgMemberSelectionCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback_data.member_id).get_client()

    if not client:
        await callback.answer("❌ Пользователь не найден.")
        return

    await callback.answer()
    await state.set_data({
        "org_id": callback_data.org_id,
        "member_id": client.userdata.user_id
    })
    await state.set_state(OrgRemoveMemberStates.confirm)
    await callback.message.answer(
        f"⚠️ <b>Подтверди удаление пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) из организации.</b>",
        reply_markup=preview_keyboard()
    )

@router.callback_query(PreviewCallbackData.filter(), OrgRemoveMemberStates.confirm)
async def org_remove_member_confirm_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    member_id: int = data["member_id"]
    org_id: int = data["org_id"]

    await callback.answer()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.answer("❌ Удаление пользователя из организации отменено.")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await callback.message.answer("❌ Организация не найдена.")
        return

    if org.remove_member(member_id):
        client = ClientFactory(user_id=member_id).get_client()
        client.clear_subscription()
        peers = client.get_all_peers(protocol_specific=True)
        disable_peers(wghub, xray_worker, peers, client)

        if xray_worker.remnawave:
            xray_worker.remnawave_update_user(
                client.userdata,
                expire_at=utcnow()
            )

        await callback.message.answer(f"✅ Пользователь с ID {member_id} был удалён из организации <code>{org.orgdata.name}</code>.")
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(
                chat_id=member_id,
                text=f"ℹ️ Вы были исключены из организации <code>{org.orgdata.name}</code>. "
                "Вам более не предоставляется доступ к сервисам Heaven's Gate без подписки.\n\n"
                "Если вы считаете, что это произошло по ошибке, пожалуйста, свяжитесь с администрацией или ответственным представителем организации."
            )
        bot_logger.info(f"User (ID: {member_id}) was removed from organization {org.orgdata.name} (ID: {org.orgdata.org_id}) by admin {callback.from_user.id}.")
    else:
        await callback.message.answer(f"❌ Не удалось удалить пользователя из организации. Возможно, он не является членом организации.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.ADD_OWNER)
)
async def add_org_owner_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    clients = [
        client for client in ClientFactory.select_clients()
        if not org.is_user_owner(client.userdata.user_id)
    ]

    if not clients:
        await callback.answer("❌ Нет пользователей, которых можно назначить владельцем организации.")
        return

    paginator = OrgMembersInlineKeyboardPaginator(
        clients,
        router,
        chat_id=callback.message.chat.id,
        org_id=callback_data.org_id,
        action=OrgActionsEnum.ADD_OWNER,
        is_admin=callback_data.is_admin,
        callback_prefix="org_add_owner_",
        allow_manual_input=True
    )

    await callback.answer()
    await callback.message.answer(
        "👑 Выбери пользователя, которого нужно назначить владельцем организации:",
        reply_markup=paginator.markup
    )

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.ADD_OWNER_MANUAL)
)
async def add_org_owner_manual_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        f"🆔 Введи ID пользователя, которого необходимо назначить владельцем организации",
        reply_markup=cancel_keyboard()
    )
    await state.update_data(org_id=callback_data.org_id)
    await state.set_state(OrgAddOwnerStates.owner_id_entering)

    await callback.answer()

@router.callback_query(
    OrgMemberSelectionCallbackData.filter(F.action == OrgActionsEnum.ADD_OWNER)
)
async def select_org_owner_to_add_callback(callback: CallbackQuery, callback_data: OrgMemberSelectionCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback_data.member_id).get_client()

    if not client:
        await callback.answer("❌ Пользователь не найден.")
        return

    await callback.answer()
    await state.set_data({
        "org_id": callback_data.org_id,
        "owner_id": client.userdata.user_id
    })
    await state.set_state(OrgAddOwnerStates.confirm)
    await callback.message.edit_text(
        f"⚠️ <b>Подтверди назначение пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) владельцем организации.</b>",
        reply_markup=preview_keyboard()
    )

@router.callback_query(PreviewCallbackData.filter(), OrgAddOwnerStates.confirm)
async def org_add_owner_confirm_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    owner_id: int = data["owner_id"]
    org_id: int = data["org_id"]

    await callback.answer()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.edit_text("❌ Назначение владельца отменено.")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await callback.message.edit_text("❌ Организация не найдена.")
        return

    if org.add_owner(owner_id):
        await callback.message.edit_text(f"✅ Пользователь с ID {owner_id} назначен владельцем организации <code>{org.orgdata.name}</code>.")
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(
                chat_id=owner_id,
                text=f"👑 Вы были назначены владельцем организации <code>{org.orgdata.name}</code>. "
                "Теперь вы можете просматривать информацию об организации командой /org.\n\n"
                "Если вы считаете, что это произошло по ошибке, пожалуйста, свяжитесь с администрацией."
            )
        bot_logger.info(f"User (ID: {owner_id}) was added as owner of organization {org.orgdata.name} (ID: {org.orgdata.org_id}) by admin {callback.from_user.id}.")
    else:
        await callback.message.answer(f"❌ Не удалось назначить владельца. Возможно, он уже является владельцем другой организации.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.REMOVE_OWNER)
)
async def remove_org_owner_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    owners = org.get_owners(as_client=True)

    if not owners:
        await callback.answer("❌ У организации нет владельцев.")
        return

    paginator = OrgMembersInlineKeyboardPaginator(
        owners,
        router,
        chat_id=callback.message.chat.id,
        org_id=callback_data.org_id,
        action=OrgActionsEnum.REMOVE_OWNER,
        is_admin=callback_data.is_admin,
        callback_prefix="org_remove_owner_",
        allow_manual_input=True
    )

    await callback.answer()
    await callback.message.answer(
        "👑 Выбери пользователя, которого нужно снять с должности владельца:",
        reply_markup=paginator.markup
    )

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.REMOVE_OWNER_MANUAL)
)
async def remove_org_owner_manual_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        f"🆔 Введи ID пользователя, которого необходимо снять с должности владельца организации",
        reply_markup=cancel_keyboard()
    )
    await state.update_data(org_id=callback_data.org_id)
    await state.set_state(OrgRemoveOwnerStates.owner_id_entering)

    await callback.answer()

@router.callback_query(
    OrgMemberSelectionCallbackData.filter(F.action == OrgActionsEnum.REMOVE_OWNER)
)
async def select_org_owner_to_remove_callback(callback: CallbackQuery, callback_data: OrgMemberSelectionCallbackData, state: FSMContext):
    client = ClientFactory(user_id=callback_data.member_id).get_client()

    if not client:
        await callback.answer("❌ Пользователь не найден.")
        return

    await callback.answer()
    await state.set_data({
        "org_id": callback_data.org_id,
        "owner_id": client.userdata.user_id
    })
    await state.set_state(OrgRemoveOwnerStates.confirm)
    await callback.message.edit_text(
        f"⚠️ <b>Подтверди снятие пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) с должности владельца организации.</b>",
        reply_markup=preview_keyboard()
    )

@router.callback_query(PreviewCallbackData.filter(), OrgRemoveOwnerStates.confirm)
async def org_remove_owner_confirm_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    owner_id: int = data["owner_id"]
    org_id: int = data["org_id"]

    await callback.answer()
    await callback.message.delete()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.edit_text("❌ Снятие владельца отменено.")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await callback.message.edit_text("❌ Организация не найдена.")
        return

    if org.remove_owner(owner_id):
        await callback.message.edit_text(f"✅ Пользователь с ID {owner_id} снят с должности владельца организации <code>{org.orgdata.name}</code>.")
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(
                chat_id=owner_id,
                text=f"ℹ️ Вы были сняты с должности владельца организации <code>{org.orgdata.name}</code>.\n\n"
                "Если вы считаете, что это произошло по ошибке, пожалуйста, свяжитесь с администрацией."
            )
        bot_logger.info(f"User (ID: {owner_id}) was removed as owner of organization {org.orgdata.name} (ID: {org.orgdata.org_id}) by admin {callback.from_user.id}.")
    else:
        await callback.message.edit_text(f"❌ Не удалось снять владельца. Возможно, он не является владельцем этой организации.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.VIEW_MEMBERS)
)
async def view_org_members_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    members = org.get_members(as_client=True)

    if not members:
        await callback.answer("❌ В организации нет участников.")
        return

    paginator = OrgMembersInlineKeyboardPaginator(
        members,
        router,
        chat_id=callback.message.chat.id,
        org_id=callback_data.org_id,
        action=OrgActionsEnum.VIEW_MEMBERS,
        is_admin=callback_data.is_admin,
        callback_prefix="org_view_members_"
    )

    await callback.answer()
    await callback.message.answer(
        "👥 Участники организации:",
        reply_markup=paginator.markup
    )

@router.callback_query(
    OrgMemberSelectionCallbackData.filter(F.action == OrgActionsEnum.VIEW_MEMBERS)
)
async def view_org_member_callback(callback: CallbackQuery, callback_data: OrgMemberSelectionCallbackData):
    client = ClientFactory(user_id=callback_data.member_id).get_client()

    if not client:
        await callback.answer("❌ Пользователь не найден.")
        return

    await callback.answer(f"👤 {client.userdata.name} ({client.userdata.user_id})")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.EXTEND_SUBSCRIPTION_TIME)
)
async def extend_org_subscription_dialog_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    keyboard = build_org_extend_time_keyboard(callback_data.org_id)
    keyboard.inline_keyboard.append(cancel_keyboard().inline_keyboard[0])
    await callback.answer()
    await callback.message.answer("🕒 На сколько продлить подписку организации?", reply_markup=keyboard)

@router.callback_query(
    OrgTimeExtenderCallbackData.filter(F.extend_for != "custom")
)
async def extend_org_subscription_time_callback(callback: CallbackQuery, callback_data: OrgTimeExtenderCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    time_to_add = parse_time(callback_data.extend_for)

    if not time_to_add:
        bot_logger.warning(f"Invalid time format, couldn't parse: {callback_data.extend_for}")
        await callback.answer(f"❌ Неправильный формат времени: {callback_data.extend_for}")
        return

    if extend_organization_subscription_time(org, time_to_add):
        until = fmt_msk_datetime(org.orgdata.subscription_expiry, MSK_DATETIME_SECONDS_FORMAT)
        await callback.answer(f"✅ Подписка организации продлена до {until} (+{callback_data.extend_for}).")
    else:
        await callback.answer(f"❓ Что-то пошло не так во время операции. Проверь логи.")

@router.callback_query(
    OrgTimeExtenderCallbackData.filter(F.extend_for == "custom")
)
async def extend_org_subscription_time_custom(callback: CallbackQuery, callback_data: OrgTimeExtenderCallbackData, state: FSMContext):
    await callback.answer()
    await callback.message.edit_text(
        f"📅 Введи время, на которое ты хочешь продлить доступ в формате "
        "<code>число</code> + <code>(d -- дни, w -- недели, M -- месяцы, Y -- годы)</code>: "
    )
    await callback.message.edit_reply_markup(reply_markup=cancel_keyboard())
    await state.set_data({"org_id": callback_data.org_id, "extend_for": callback_data.extend_for})
    await state.set_state(OrgExtendSubStates.time_entering)

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.CONTACT_ADMINS)
)
async def org_contact_admins_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData, state: FSMContext):
    await callback.answer()

    await callback.message.answer(
        "💬 <b>Введите сообщение, которое необходимо отправить администрации от имени организации:</b>",
        reply_markup=cancel_keyboard()
    )
    await state.update_data(org_id=callback_data.org_id)
    await state.set_state(OrgContactAdminsStates.message_entering)

@router.callback_query(PreviewCallbackData.filter(), OrgContactAdminsStates.confirm)
async def org_contact_admins_confirm_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    org_id: int = data["org_id"]
    message: str = data["message"]

    await callback.answer()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.answer("❌ Отправка сообщения отменена.")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await callback.message.answer("❌ Организация не найдена.")
        return

    # ? add reply to organization button to the keyboard
    keyboard = build_reply_to_message_keyboard(callback.from_user.id)
    keyboard.inline_keyboard.append(build_reply_to_org_message_keyboard(org_id).inline_keyboard[0])

    for admin_id in bot_cfg.admins:
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(
                chat_id=admin_id,
                text=f"📩 <b>Сообщение от организации <code>{org.orgdata.name}</code> (ID: {org.orgdata.org_id}):</b>\n\n"
                f"{message}\n\n"
                f"📬 <b>Отправитель</b> (владелец): {callback.from_user.username or callback.from_user.first_name} ({callback.from_user.id})\n\n"

            f"Ответить на сообщение отправителю или всем владельцам организации можно по кнопке ниже.",
            reply_markup=keyboard
        )
    bot_logger.info(f"Message from organization {org.orgdata.name} (ID: {org.orgdata.org_id}) was sent to admins by owner {callback.from_user.id}.")
    await callback.message.answer("✅ Сообщение отправлено администраторам.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.CONTACT_ORG)
)
async def org_contact_org_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData, state: FSMContext):
    await callback.answer()

    await callback.message.answer(
        "💬 <b>Введите сообщение, которое необходимо отправить владельцам организации:</b>",
        reply_markup=cancel_keyboard()
    )
    await state.update_data(org_id=callback_data.org_id)
    await state.set_state(OrgContactOrgStates.message_entering)

@router.callback_query(PreviewCallbackData.filter(), OrgContactOrgStates.confirm)
async def org_contact_org_confirm_callback(callback: CallbackQuery, callback_data: PreviewCallbackData, state: FSMContext):
    data = await state.get_data()
    org_id: int = data["org_id"]
    message: str = data["message"]

    await callback.answer()
    await callback.message.delete()
    await state.clear()
    if callback_data.answer == YesOrNoEnum.ANSWER_NO:
        await callback.message.answer("❌ Отправка сообщения отменена.")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await callback.message.answer("❌ Организация не найдена.")
        return

    owners = org.get_owners()
    if not owners:
        await callback.message.answer("❌ У организации нет владельцев, которым можно отправить сообщение.")
        return

    for owner in owners:
        with suppress(TelegramForbiddenError, TelegramBadRequest):
            await callback.bot.send_message(
                chat_id=owner.user_id,
                text=f"📩 <b>Сообщение от администрации Heaven's Gate для организации <code>{org.orgdata.name}</code>:</b>\n\n"
                f"{message}"
            )
    bot_logger.info(f"Message for organization {org.orgdata.name} (ID: {org.orgdata.org_id}) was sent to owners by admin {callback.from_user.id}.")
    await callback.message.answer("✅ Сообщение отправлено владельцам организации.")

@router.callback_query(
    OrgActionsCallbackData.filter(F.action == OrgActionsEnum.REFRESH_ORG)
)
async def refresh_org_callback(callback: CallbackQuery, callback_data: OrgActionsCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    await callback.answer(f"Данные организации {org.orgdata.name} обновлены.")
    with suppress(TelegramBadRequest):
        await callback.message.edit_text(
            build_organization_info(org),
            reply_markup=build_org_actions_keyboard(org.orgdata.org_id, is_admin=callback_data.is_admin)
        )

@router.callback_query(GetOrgCallbackData.filter())
async def get_org_callback(callback: CallbackQuery, callback_data: GetOrgCallbackData):
    org = OrganizationFactory.get_by_id(callback_data.org_id)
    if not org:
        await callback.answer("❌ Организация не найдена.")
        return

    await callback.answer()
    org_info = build_organization_info(org)
    await callback.message.answer(
        org_info,
        reply_markup=build_org_actions_keyboard(org.orgdata.org_id, is_admin=True)
    )

@router.callback_query(BroadcastCallbackData.filter())
async def select_broadcast_recipients(callback: CallbackQuery, callback_data: BroadcastCallbackData, state: FSMContext):
    await callback.answer()

    clients = []
    match callback_data.whom:
        case BroadcastEnum.SEND_TO_ALL:
            clients = [client.userdata.user_id for client in ClientFactory.select_clients()]
        case BroadcastEnum.SEND_TO_ACTIVE_USERS:
            # ? client status is not a reliable indicator of subscription status by now.
            clients = [
                client.userdata.user_id for client in ClientFactory.select_clients()
                if client.userdata.subscription_expiry
                and client.userdata.subscription_expiry > utcnow()
            ]
        case BroadcastEnum.SEND_TO_CLEAR_USERS:
            clients = [
                client.userdata.user_id for client in ClientFactory.select_clients()
                if client.userdata.subscription_expiry
                and client.userdata.subscription_expiry > utcnow()
                and client.userdata.subscription_type == SubscriptionType.CLEAR
            ]
        case _:
            ...

    if not clients:
        await callback.message.answer("❌ Нет пользователей, которым можно отправить сообщение.")
        await callback.message.delete()
        return

    await state.set_data({
        "recipients": clients,
        "whom": callback_data.whom
    })
    await state.set_state(BroadcastStates.message_entering)
    await callback.message.edit_text("✏️ Введи сообщение для рассылки:", reply_markup=cancel_keyboard())
