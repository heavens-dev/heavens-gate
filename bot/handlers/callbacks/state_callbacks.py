from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.handlers.keyboards import (build_reply_to_message_keyboard,
                                    preview_keyboard)
from bot.utils.message_utils import preview_message
from bot.utils.orgs_helper import extend_organization_subscription_time
from bot.utils.states import (AddPeerStates, AddUserStates, BroadcastStates,
                              ContactAdminStates, ExtendTimeStates,
                              OrgAddMemberStates, OrgAddOwnerStates,
                              OrgContactAdminsStates, OrgContactOrgStates,
                              OrgExtendSubStates, OrgRemoveMemberStates,
                              OrgRemoveOwnerStates, RenamePeerStates,
                              WhisperStates)
from bot.utils.user_helper import (extend_users_subscription_time,
                                   is_valid_user_id)
from config.loader import (bot_cfg, bot_instance, ip_queue, wghub, xray_cfg,
                           xray_worker)
from core.db.db_works import ClientFactory, OrganizationFactory
from core.db.enums import ClientStatusChoices, ProtocolType
from core.logs import bot_logger
from core.utils.date_utils import parse_time

router = Router(name="state_callbacks")


@router.message(RenamePeerStates.name_entering)
async def finally_change_peer_name(message: Message, state: FSMContext):
    new_name = message.text

    if new_name.lower() in ["отмена", "cancel"]:
        await state.clear()
        await message.answer("❌ Действие отменено.")
        return

    if len(new_name) >= 16:
        await message.answer("❌ Название конфига должно содержать меньше 16 символов!")
        await state.clear()
        return

    data = await state.get_data()
    user_id, peer_id = data.values()
    client = ClientFactory(user_id=user_id).get_client()
    client.change_peer_name(peer_id, new_name)
    xray_worker.update_peer(
        ClientFactory.get_xray_peer(peer_id)
    )
    await state.clear()
    await message.answer("✅ Конфиг был успешно переименован!")

@router.message(ContactAdminStates.message_entering)
async def contact_admin(message: Message, state: FSMContext):
    await state.clear()
    if message.text.lower() in ["отмена", "cancel"]:
        await message.answer("❌ Действие отменено.")
        return

    for admin_id in bot_cfg.admins:
        await bot_instance.send_message(
            chat_id=admin_id,
            text=f"📩 Сообщение от пользователя {message.from_user.username} ({message.from_user.id}):\n\n{message.text}"
            f"\n\n🔗 Ответить на сообщение: <code>/whisper {message.from_user.id}</code> или по кнопке ниже.",
            reply_markup=build_reply_to_message_keyboard()
        )
    await message.answer("✅ Сообщение отправлено администраторам. Ожидай обратной связи.")

@router.message(ExtendTimeStates.time_entering)
async def extend_usage_time_custom_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    user_id, _ = data.values()

    await state.clear()

    time_to_add = parse_time(message.text)

    if not time_to_add:
        await message.answer(f"❌ Неправильный формат времени: {message.text}")
        return

    client = ClientFactory(user_id=user_id).get_client()

    if client.userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED:
        await message.answer(
            f"❌ Невозможно продлить подписку для заблокированного пользователя {client.userdata.name}. "
            "Разблокируй его сначала."
        )
        return

    if extend_users_subscription_time(client, time_to_add):
        await message.answer(f"✅ Время использования продлено на {message.text}.")
    else:
        await message.answer(f"❓ Что-то пошло не так во время операции. Проверь логи.")

@router.message(WhisperStates.message_entering)
async def whisper_state(message: Message, state: FSMContext):
    user_id = (await state.get_data())["user_id"]
    if message.text.lower() in ["отмена", "cancel"]:
        await message.answer("❌ Действие отменено.")
        await state.clear()
        return

    await preview_message(message.text, message.from_user.id, state, [user_id])

@router.message(AddPeerStates.select_amount)
async def add_peers(message: Message, state: FSMContext):
    await message.delete()
    data = await state.get_data()
    client = ClientFactory(user_id=data["user_id"]).get_client()

    try:
        for _ in range(int(message.text)):
            match data["protocol"]:
                case ProtocolType.WIREGUARD | ProtocolType.AMNEZIA_WIREGUARD:
                    ip_addr = ip_queue.get_ip()
                    peer = client.add_wireguard_peer(
                        ip_addr,
                        is_amnezia=data["protocol"] == ProtocolType.AMNEZIA_WIREGUARD
                    )
                    wghub.add_peer(peer)
                case ProtocolType.XRAY:
                    peer = client.add_xray_peer(
                        # hardcoded flow, but it's okay
                        flow="xtls-rprx-vision",
                        inbound_id=xray_cfg.inbound_id,
                    )
                    xray_worker.add_peers(
                        peer.inbound_id,
                        [peer],
                        client.userdata.subscription_expiry,
                        client.userdata.vless_sub_token
                    )
                case _:
                    raise TypeError("Unknown protocol type")
        await message.answer("✅ Пиры были успешно добавлены.")
    except ValueError:
        await message.answer("❌ Неправильный формат количества пиров. Введи число.")
    except IndexError:
        await message.answer("❌ Недостаточно свободных IP-адресов.")
        bot_logger.error("Tried to add a peer, but no IP addresses are available.")
    except Exception as e:
        await message.answer(f"❌ Произошла ошибка при добавлении пиров: {e}")
        bot_logger.exception(f"Error while adding peers: {e}")
    finally:
        await state.clear()
        return

@router.message(AddUserStates.credentials_entering)
async def verify_user_credentials(message: Message, state: FSMContext):
    if message.text.lower() in ["отмена", "cancel"]:
        await message.answer("❌ Действие отменено.")
        await state.clear()
        return

    # split only on the first ':' to allow ':' in name
    if ":" not in message.text:
        await message.answer("❌ Неправильный формат данных. Введи их в формате <code>user_id:name</code>.")
        await state.clear()
        return

    user_id_raw, name_raw = message.text.split(":", 1)
    user_id = user_id_raw.strip()
    name = name_raw.strip()

    if not is_valid_user_id(user_id):
        await message.answer("❌ ID пользователя должен быть числом.")
        await state.clear()
        return

    if not name:
        await message.answer("❌ Имя пользователя не должно быть пустым.")
        await state.clear()
        return

    if any(ch.isspace() for ch in name):
        await message.answer("❌ Имя пользователя не должно содержать пробелов.")
        await state.clear()
        return

    await state.set_state(AddUserStates.preview_entering)
    await state.set_data({"user_id": int(user_id), "name": name})

    await message.answer(
        f"⚠️ <b>Подтверди создание пользователя с ID <code>{user_id}</code> и именем <code>{name}</code>.</b> "
        "Изменить ID будет нельзя!",
        reply_markup=preview_keyboard()
    )

@router.message(OrgAddMemberStates.member_id_entering)
async def org_add_member(message: Message, state: FSMContext):
    if not is_valid_user_id(message.text):
        await message.answer("❌ ID пользователя должен быть числом.")
        await state.clear()
        return

    client = ClientFactory(user_id=int(message.text)).get_client()
    if not client:
        await message.answer("❌ Пользователь с таким ID не найден.")
        await state.clear()
        return

    await message.answer(
        f"⚠️ <b>Подтверди добавление пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) в организацию.</b> ",
        reply_markup=preview_keyboard()
    )
    await state.update_data({"member_id": client.userdata.user_id})
    await state.set_state(OrgAddMemberStates.confirm)

@router.message(OrgRemoveMemberStates.member_id_entering)
async def org_remove_member(message: Message, state: FSMContext):
    if not is_valid_user_id(message.text):
        await message.answer("❌ ID пользователя должен быть числом.")
        await state.clear()
        return

    client = ClientFactory(user_id=int(message.text)).get_client()
    if not client:
        await message.answer("❌ Пользователь с таким ID не найден.")
        await state.clear()
        return

    org = OrganizationFactory.get_by_id((await state.get_data())["org_id"])
    if not org:
        await message.answer("❌ Организация не найдена.")
        await state.clear()
        return

    if not org.is_user_member(client.userdata.user_id):
        await message.answer("❌ Пользователь не является членом этой организации.")
        await state.clear()
        return

    await message.answer(
        f"⚠️ <b>Подтверди удаление пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) из организации.</b> ",
        reply_markup=preview_keyboard()
    )
    await state.update_data({"member_id": client.userdata.user_id})
    await state.set_state(OrgRemoveMemberStates.confirm)

@router.message(OrgAddOwnerStates.owner_id_entering)
async def org_add_owner(message: Message, state: FSMContext):
    if not is_valid_user_id(message.text):
        await message.answer("❌ ID пользователя должен быть числом.")
        await state.clear()
        return

    client = ClientFactory(user_id=int(message.text)).get_client()
    if not client:
        await message.answer("❌ Пользователь с таким ID не найден.")
        await state.clear()
        return

    org = OrganizationFactory.get_by_id((await state.get_data())["org_id"])
    if not org:
        await message.answer("❌ Организация не найдена.")
        await state.clear()
        return

    if org.is_user_owner(client.userdata.user_id):
        await message.answer("❌ Пользователь уже является владельцем организации.")
        await state.clear()
        return

    await message.answer(
        f"⚠️ <b>Подтверди назначение пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) владельцем организации.</b> ",
        reply_markup=preview_keyboard()
    )
    await state.update_data({"owner_id": client.userdata.user_id})
    await state.set_state(OrgAddOwnerStates.confirm)

@router.message(OrgRemoveOwnerStates.owner_id_entering)
async def org_remove_owner(message: Message, state: FSMContext):
    if not is_valid_user_id(message.text):
        await message.answer("❌ ID пользователя должен быть числом.")
        await state.clear()
        return

    client = ClientFactory(user_id=int(message.text)).get_client()
    if not client:
        await message.answer("❌ Пользователь с таким ID не найден.")
        await state.clear()
        return

    org = OrganizationFactory.get_by_id((await state.get_data())["org_id"])
    if not org:
        await message.answer("❌ Организация не найдена.")
        await state.clear()
        return

    if not org.is_user_owner(client.userdata.user_id):
        await message.answer("❌ Пользователь не является владельцем этой организации.")
        await state.clear()
        return

    await message.answer(
        f"⚠️ <b>Подтверди снятие пользователя {client.userdata.name} "
        f"(<code>{client.userdata.user_id}</code>) с должности владельца организации.</b> ",
        reply_markup=preview_keyboard()
    )
    await state.update_data({"owner_id": client.userdata.user_id})
    await state.set_state(OrgRemoveOwnerStates.confirm)

@router.message(OrgExtendSubStates.time_entering)
async def extend_org_subscription_time_custom_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    org_id = data["org_id"]

    await state.clear()

    time_to_add = parse_time(message.text)

    if not time_to_add:
        await message.answer(f"❌ Неправильный формат времени: {message.text}")
        return

    org = OrganizationFactory.get_by_id(org_id)
    if not org:
        await message.answer("❌ Организация не найдена.")
        return

    if extend_organization_subscription_time(org, time_to_add):
        await message.answer(f"✅ Время использования организации продлено на {message.text}.")
        if any(member.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED
                for member in org.get_members()):
            await message.answer(
                "⚠️ Внимание! Некоторые пользователи организации заблокированы вручную: "
                "срок подписки им продлён, но блокировка снята не будет."
            )
    else:
        await message.answer(f"❓ Что-то пошло не так во время операции. Проверь логи.")

@router.message(OrgContactAdminsStates.message_entering)
async def org_contact_admins_preview_message(message: Message, state: FSMContext):
    if message.text.lower() in ["отмена", "cancel"]:
        await message.answer("❌ Действие отменено.")
        await state.clear()
        return

    await message.answer(
        f"⚠️ <b>Подтверди отправку сообщения администраторам от имени организации:</b>\n\n"
        f"<blockquote>{message.text}</blockquote>",
        reply_markup=preview_keyboard()
    )
    await state.update_data({"message": message.text})
    await state.set_state(OrgContactAdminsStates.confirm)

@router.message(OrgContactOrgStates.message_entering)
async def org_contact_org_preview_message(message: Message, state: FSMContext):
    if message.text.lower() in ["отмена", "cancel"]:
        await message.answer("❌ Действие отменено.")
        await state.clear()
        return

    await message.answer(
        f"⚠️ <b>Подтверди отправку сообщения владельцам организации:</b>\n\n"
        f"<blockquote>{message.text}</blockquote>",
        reply_markup=preview_keyboard()
    )
    await state.update_data({"message": message.text})
    await state.set_state(OrgContactOrgStates.confirm)

@router.message(BroadcastStates.message_entering)
async def broadcast_preview_message(message: Message, state: FSMContext):
    if message.text.lower() in ["отмена", "cancel"]:
        await message.answer("❌ Действие отменено.")
        await state.clear()
        return

    data = await state.get_data()
    recipients = data["recipients"]

    await preview_message(message.text, message.from_user.id, state, recipients)
