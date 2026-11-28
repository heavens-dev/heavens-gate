from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from core.db.db_works import (Client, ClientFactory, NotificationRepository,
                              OrganizationFactory)
from core.db.enums import (ClientStatusChoices, NotificationKindChoices,
                           NotificationStatusChoices, SubscriptionType)
from core.db.model_serializer import Notification
from core.db.models import NotificationModel
from core.utils.date_utils import utcnow
from core.utils.peers_utils import disable_peers
from core.watchdog.events import IntervalEvents


@pytest.fixture
def interval_events(db, wg_hub, xray_worker):
    return IntervalEvents(wg_hub, xray_worker,
                          tick=timedelta(seconds=60),
                          warning_days=(3, 1),
                          org_warning_days=(7, 3, 1),
                          grace=timedelta(hours=24))


def create_due_notification(subject_id: int, expiry, threshold: int = 1,
                            kind: NotificationKindChoices = NotificationKindChoices.KIND_WARNING,
                            fire_at=None):
    return NotificationModel.create(
        kind=kind.value,
        subject_id=subject_id,
        threshold=threshold,
        expiry_date=expiry,
        fire_at=fire_at or utcnow() - timedelta(hours=1),
    )


@pytest.mark.asyncio
async def test_reconcile_plans_rows_for_client_in_horizon(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=3, hours=12))
    await interval_events.notifications_reconcile_tick()
    rows = list(NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_WARNING.value))
    assert sorted(r.threshold for r in rows) == [1, 3]


@pytest.mark.asyncio
async def test_reconcile_ignores_past_moments(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(hours=12))
    await interval_events.notifications_reconcile_tick()
    assert NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_WARNING.value).count() == 0


@pytest.mark.asyncio
async def test_reconcile_plans_only_future_moments(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=2))
    await interval_events.notifications_reconcile_tick()
    rows = list(NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_WARNING.value))
    assert [r.threshold for r in rows] == [1]


@pytest.mark.asyncio
async def test_reconcile_renews_on_expiry_change(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=30))
    await interval_events.notifications_reconcile_tick()
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=3, hours=12))
    await interval_events.notifications_reconcile_tick()
    assert NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_WARNING.value).count() == 2


@pytest.mark.asyncio
async def test_reconcile_marks_old_rows_skipped_on_renewal(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=3, hours=12))
    await interval_events.notifications_reconcile_tick()
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=5))
    await interval_events.notifications_reconcile_tick()

    statuses = sorted(
        (row.status, row.threshold)
        for row in NotificationModel.select().where(
            NotificationModel.kind == NotificationKindChoices.KIND_WARNING.value)
    )
    assert statuses == [
        (NotificationStatusChoices.STATUS_PENDING.value, 1),
        (NotificationStatusChoices.STATUS_PENDING.value, 3),
        (NotificationStatusChoices.STATUS_SKIPPED.value, 1),
        (NotificationStatusChoices.STATUS_SKIPPED.value, 3),
    ]


@pytest.mark.asyncio
async def test_reconcile_leaves_client_outside_horizon_untouched(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=30))
    await interval_events.notifications_reconcile_tick()
    assert NotificationModel.select().count() == 0


@pytest.mark.asyncio
async def test_reconcile_skips_enterprise_client(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    client = ClientFactory(user_id=1).get_client()
    client.set_subscription_type(SubscriptionType.ENTERPRISE)
    client.set_subscription_expiry(utcnow() + timedelta(days=3, hours=12))
    await interval_events.notifications_reconcile_tick()
    assert NotificationModel.select().count() == 0


@pytest.mark.asyncio
async def test_reconcile_marks_rows_older_than_grace_skipped(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=30))
    NotificationModel.create(
        kind=NotificationKindChoices.KIND_WARNING.value,
        subject_id=1,
        threshold=3,
        expiry_date=utcnow() + timedelta(days=30),
        fire_at=utcnow() - timedelta(hours=30),
    )
    await interval_events.notifications_reconcile_tick()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_reconcile_continues_after_failed_subject(interval_events, monkeypatch):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() + timedelta(days=3, hours=12))
    ClientFactory(user_id=2).get_or_create_client(name="u2")
    ClientFactory(user_id=2).get_client().set_subscription_expiry(utcnow() + timedelta(days=3, hours=12))

    original_skip_stale = NotificationRepository.skip_stale_notifications

    def failing_skip_stale(subject_id, *args, **kwargs):
        if str(subject_id) == "1":
            raise RuntimeError("boom")
        return original_skip_stale(subject_id, *args, **kwargs)

    monkeypatch.setattr(NotificationRepository, "skip_stale_notifications", staticmethod(failing_skip_stale))

    await interval_events.notifications_reconcile_tick()

    rows = NotificationRepository.select_due_notifications(utcnow() + timedelta(days=10))
    assert [row.subject_id for row in rows] == [2, 2]


def register_user(user_id: int, expiry=None):
    ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
    if expiry is not None:
        ClientFactory(user_id=user_id).get_client().set_subscription_expiry(expiry)


@pytest.mark.asyncio
async def test_expired_client_gets_expired_status(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() - timedelta(hours=1))
    await interval_events.expiry_block_tick()
    assert ClientFactory(user_id=1).get_client().userdata.status == ClientStatusChoices.STATUS_EXPIRED


@pytest.mark.asyncio
async def test_expired_client_is_not_reblocked(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() - timedelta(hours=1))
    ClientFactory(user_id=1).get_client().set_status(ClientStatusChoices.STATUS_EXPIRED)
    blocked = AsyncMock()
    interval_events.expire_date_block_observer.register(blocked)
    await interval_events.expiry_block_tick()
    await interval_events.expiry_block_tick()
    blocked.assert_not_called()


@pytest.mark.asyncio
async def test_admin_blocked_client_is_not_overwritten(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() - timedelta(hours=1))
    ClientFactory(user_id=1).get_client().set_status(ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    blocked = AsyncMock()
    interval_events.expire_date_block_observer.register(blocked)
    await interval_events.expiry_block_tick()
    blocked.assert_not_called()
    assert ClientFactory(user_id=1).get_client().userdata.status == ClientStatusChoices.STATUS_ACCOUNT_BLOCKED


@pytest.mark.asyncio
async def test_block_event_handler_sees_expired_status(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(utcnow() - timedelta(hours=1))
    seen = []

    @interval_events.expire_date_block_observer()
    async def handler(client: Client):
        stored = ClientFactory(user_id=client.userdata.user_id).get_client().userdata.status
        seen.append((client.userdata.status, stored))

    await interval_events.expiry_block_tick()

    assert seen == [(ClientStatusChoices.STATUS_EXPIRED, ClientStatusChoices.STATUS_EXPIRED)]


@pytest.mark.asyncio
async def test_due_row_is_delivered_once(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry)
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    await interval_events.notifications_delivery_tick()
    triggered.assert_awaited_once()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SENT.value]


@pytest.mark.asyncio
async def test_warning_handler_sees_sent_status(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry)
    seen = []

    @interval_events.expire_date_warning_observer()
    async def handler(client: Client):
        seen.append(NotificationModel.get().status)

    await interval_events.notifications_delivery_tick()

    assert seen == [NotificationStatusChoices.STATUS_SENT.value]


@pytest.mark.asyncio
async def test_microsecond_expiry_delivers_once_after_time_passes(interval_events, monkeypatch):
    expiry = utcnow() + timedelta(days=3, hours=12) + timedelta(microseconds=654321)
    register_user(1, expiry)
    await interval_events.notifications_reconcile_tick()
    calls = []

    @interval_events.expire_date_warning_observer()
    async def handler(client: Client):
        calls.append(client.userdata.user_id)

    fire_time = expiry.replace(microsecond=0) - timedelta(days=3) + timedelta(seconds=1)
    monkeypatch.setattr("core.watchdog.events.utcnow", lambda: fire_time)
    await interval_events.notifications_delivery_tick()
    await interval_events.notifications_delivery_tick()

    assert calls == ["1"]


@pytest.mark.asyncio
async def test_late_row_within_grace_is_delivered(interval_events):
    expiry = (utcnow() + timedelta(hours=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry, fire_at=expiry - timedelta(days=1))
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    triggered.assert_awaited_once()


@pytest.mark.asyncio
async def test_row_older_than_grace_is_not_delivered(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry, fire_at=utcnow() - timedelta(hours=30))
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_reconcile_tick()
    await interval_events.notifications_delivery_tick()
    triggered.assert_not_called()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_row_with_cleared_subscription_is_skipped(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1)
    create_due_notification(1, expiry)
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    triggered.assert_not_called()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_row_of_blocked_client_is_skipped(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry)
    ClientFactory(user_id=1).get_client().set_status(ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    triggered.assert_not_called()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_row_of_expired_client_is_skipped(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry)
    ClientFactory(user_id=1).get_client().set_status(ClientStatusChoices.STATUS_EXPIRED)
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    triggered.assert_not_called()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_row_of_enterprise_client_is_skipped(interval_events):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    create_due_notification(1, expiry)
    ClientFactory(user_id=1).get_client().set_subscription_type(SubscriptionType.ENTERPRISE)
    triggered = AsyncMock()
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    triggered.assert_not_called()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_failed_handler_does_not_stop_delivery(interval_events):
    first_expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    second_expiry = (utcnow() + timedelta(days=2)).replace(microsecond=0)
    register_user(1, first_expiry)
    register_user(2, second_expiry)
    create_due_notification(1, first_expiry)
    create_due_notification(2, second_expiry)
    triggered = AsyncMock(side_effect=[RuntimeError("boom"), None])
    interval_events.expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    assert triggered.await_count == 2
    assert sorted(row.status for row in NotificationModel.select()) == [
        NotificationStatusChoices.STATUS_SENT.value,
        NotificationStatusChoices.STATUS_SENT.value,
    ]

def create_organization(owner_ids, expiry, member_ids=()):
    org = OrganizationFactory.create_organization("Org")
    org.set_organization_expiry(expiry)
    for user_id in owner_ids:
        ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
        org.add_owner(user_id)
    for user_id in member_ids:
        ClientFactory(user_id=user_id).get_or_create_client(name=f"u{user_id}")
        org.add_member(user_id)
    return org


@pytest.mark.asyncio
async def test_org_reconcile_plans_rows_for_each_owner(interval_events):
    expiry = (utcnow() + timedelta(days=7, hours=1)).replace(microsecond=0)
    create_organization([1, 2], expiry)
    await interval_events.notifications_reconcile_tick()

    warnings = list(NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_ORG_WARNING.value))
    blocks = list(NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_ORG_BLOCK.value))
    assert len(warnings) == 6
    assert sorted({row.threshold for row in warnings}) == [1, 3, 7]
    assert len(blocks) == 2
    assert all(row.threshold == 0 for row in blocks)
    assert all(row.fire_at == expiry - timedelta(days=row.threshold) for row in warnings + blocks)


@pytest.mark.asyncio
async def test_org_warning_is_delivered_to_each_owner_once(interval_events):
    expiry = (utcnow() + timedelta(days=7, hours=1)).replace(microsecond=0)
    create_organization([1, 2], expiry)
    create_due_notification(1, expiry, 7, NotificationKindChoices.KIND_ORG_WARNING)
    create_due_notification(2, expiry, 7, NotificationKindChoices.KIND_ORG_WARNING)

    triggered = AsyncMock()
    interval_events.organization_expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    await interval_events.notifications_delivery_tick()

    assert triggered.await_count == 2
    assert sorted(row.status for row in NotificationModel.select()) == [
        NotificationStatusChoices.STATUS_SENT.value,
        NotificationStatusChoices.STATUS_SENT.value,
    ]


@pytest.mark.asyncio
async def test_org_warning_rows_fire_at_their_own_moments(interval_events, monkeypatch):
    expiry = (utcnow() + timedelta(days=7, hours=1)).replace(microsecond=0)
    create_organization([1], expiry)
    now = utcnow()
    fire_times = {
        7: now + timedelta(minutes=1),
        3: now + timedelta(minutes=2),
        1: now + timedelta(minutes=3),
    }
    for threshold, fire_at in fire_times.items():
        create_due_notification(1, expiry, threshold,
                                NotificationKindChoices.KIND_ORG_WARNING, fire_at=fire_at)

    triggered = AsyncMock()
    interval_events.organization_expire_date_warning_observer.register(triggered)
    for expected, fire_at in enumerate(fire_times.values(), start=1):
        monkeypatch.setattr("core.watchdog.events.utcnow", lambda moment=fire_at: moment)
        await interval_events.notifications_delivery_tick()
        assert triggered.await_count == expected

    assert [row.status for row in NotificationModel.select()] == [
        NotificationStatusChoices.STATUS_SENT.value,
        NotificationStatusChoices.STATUS_SENT.value,
        NotificationStatusChoices.STATUS_SENT.value,
    ]


@pytest.mark.asyncio
async def test_org_block_is_delivered_to_each_owner_once(interval_events):
    expiry = (utcnow() - timedelta(hours=1)).replace(microsecond=0)
    create_organization([1, 2], expiry)
    create_due_notification(1, expiry, 0, NotificationKindChoices.KIND_ORG_BLOCK)
    create_due_notification(2, expiry, 0, NotificationKindChoices.KIND_ORG_BLOCK)

    triggered = AsyncMock()
    interval_events.organization_expire_date_block_observer.register(triggered)
    await interval_events.notifications_delivery_tick()
    await interval_events.notifications_delivery_tick()

    assert triggered.await_count == 2


@pytest.mark.asyncio
async def test_org_row_with_changed_expiry_is_skipped(interval_events):
    expiry = (utcnow() + timedelta(days=7, hours=1)).replace(microsecond=0)
    org = create_organization([1], expiry)
    create_due_notification(1, expiry, 7, NotificationKindChoices.KIND_ORG_WARNING)
    org.set_organization_expiry(expiry + timedelta(days=10))

    triggered = AsyncMock()
    interval_events.organization_expire_date_warning_observer.register(triggered)
    await interval_events.notifications_delivery_tick()

    triggered.assert_not_called()
    assert [row.status for row in NotificationModel.select()] == [NotificationStatusChoices.STATUS_SKIPPED.value]


@pytest.mark.asyncio
async def test_expired_organization_members_are_blocked_once(interval_events):
    expiry = (utcnow() - timedelta(hours=1)).replace(microsecond=0)
    create_organization([1], expiry, member_ids=(2, 3))

    with patch("core.watchdog.events.disable_peers") as disable_mock:
        await interval_events.expiry_block_tick()
        await interval_events.expiry_block_tick()

    assert disable_mock.call_count == 2
    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_EXPIRED
    assert ClientFactory(user_id=3).get_client().userdata.status == ClientStatusChoices.STATUS_EXPIRED


@pytest.mark.asyncio
async def test_org_block_retries_only_failed_member(interval_events):
    expiry = (utcnow() - timedelta(hours=1)).replace(microsecond=0)
    create_organization([1], expiry, member_ids=(2, 3))
    original_disable_peers = disable_peers
    calls = []

    def flaky_disable_peers(wg_hub, xray, peers, client=None):
        calls.append(client.userdata.user_id)
        if str(client.userdata.user_id) == "2":
            raise RuntimeError("boom")
        return original_disable_peers(wg_hub, xray, peers, client=client)

    with patch("core.watchdog.events.disable_peers", side_effect=flaky_disable_peers):
        await interval_events.expiry_block_tick()
        await interval_events.expiry_block_tick()

    assert calls.count("2") == 2
    assert calls.count("3") == 1
    assert ClientFactory(user_id=2).get_client().userdata.status == ClientStatusChoices.STATUS_CREATED
    assert ClientFactory(user_id=3).get_client().userdata.status == ClientStatusChoices.STATUS_EXPIRED


@pytest.mark.asyncio
async def test_org_reconcile_marks_old_rows_skipped_on_renewal(interval_events):
    expiry = (utcnow() + timedelta(days=7, hours=1)).replace(microsecond=0)
    org = create_organization([1], expiry)
    await interval_events.notifications_reconcile_tick()

    renewed_expiry = (utcnow() + timedelta(days=7, hours=12)).replace(microsecond=0)
    org.set_organization_expiry(renewed_expiry)
    await interval_events.notifications_reconcile_tick()

    statuses = sorted((row.status, row.threshold) for row in NotificationModel.select())
    assert statuses == [
        (NotificationStatusChoices.STATUS_PENDING.value, 0),
        (NotificationStatusChoices.STATUS_PENDING.value, 1),
        (NotificationStatusChoices.STATUS_PENDING.value, 3),
        (NotificationStatusChoices.STATUS_PENDING.value, 7),
        (NotificationStatusChoices.STATUS_SKIPPED.value, 0),
        (NotificationStatusChoices.STATUS_SKIPPED.value, 1),
        (NotificationStatusChoices.STATUS_SKIPPED.value, 3),
        (NotificationStatusChoices.STATUS_SKIPPED.value, 7),
    ]


@pytest.mark.asyncio
async def test_personal_reconcile_does_not_touch_org_rows(interval_events):
    personal_expiry = (utcnow() + timedelta(days=3, hours=12)).replace(microsecond=0)
    org_expiry = (utcnow() + timedelta(days=7, hours=1)).replace(microsecond=0)
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=1).get_client().set_subscription_expiry(personal_expiry)
    create_organization([1], org_expiry)

    await interval_events.notifications_reconcile_tick()

    personal = list(NotificationModel.select().where(NotificationModel.kind == NotificationKindChoices.KIND_WARNING.value))
    org_rows = list(NotificationModel.select().where(NotificationModel.kind != NotificationKindChoices.KIND_WARNING.value))
    assert sorted(row.threshold for row in personal) == [1, 3]
    assert len(org_rows) == 4
    assert all(row.status == NotificationStatusChoices.STATUS_PENDING.value for row in personal + org_rows)

def test_select_expiring_clients_skips_inactive_statuses(db):
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    register_user(1, expiry)
    register_user(2, expiry)
    register_user(3, expiry)
    ClientFactory(user_id=1).get_client().set_status(ClientStatusChoices.STATUS_ACCOUNT_BLOCKED)
    ClientFactory(user_id=2).get_client().set_status(ClientStatusChoices.STATUS_EXPIRED)

    clients = ClientFactory.select_expiring_clients(expiry)

    assert [str(client.userdata.user_id) for client in clients] == ["3"]


@pytest.mark.asyncio
async def test_prune_removes_only_old_notification_rows(interval_events):
    ClientFactory(user_id=1).get_or_create_client(name="u1")
    ClientFactory(user_id=2).get_or_create_client(name="u2")
    expiry = (utcnow() + timedelta(days=1)).replace(microsecond=0)
    NotificationModel.create(kind=NotificationKindChoices.KIND_WARNING.value, subject_id=1,
                             threshold=1, expiry_date=expiry, fire_at=expiry,
                             created_at=utcnow() - timedelta(days=91))
    NotificationModel.create(kind=NotificationKindChoices.KIND_WARNING.value, subject_id=2,
                             threshold=1, expiry_date=expiry, fire_at=expiry,
                             created_at=utcnow() - timedelta(days=1))

    await interval_events.prune_notification_rows()

    assert [Notification.model_validate(row).subject_id for row in NotificationModel.select()] == [2]


@pytest.mark.asyncio
async def test_org_block_row_is_planned_for_expiry_missed_by_downtime(interval_events):
    expiry = (utcnow() - timedelta(hours=1)).replace(microsecond=0)
    create_organization([1], expiry)

    await interval_events.notifications_reconcile_tick()

    blocks = list(NotificationModel.select().where(
        NotificationModel.kind == NotificationKindChoices.KIND_ORG_BLOCK.value))
    assert len(blocks) == 1
    assert blocks[0].fire_at == expiry

    triggered = AsyncMock()
    interval_events.organization_expire_date_block_observer.register(triggered)
    await interval_events.notifications_delivery_tick()

    triggered.assert_awaited_once()


@pytest.mark.asyncio
async def test_org_block_row_is_not_planned_beyond_grace(interval_events):
    expiry = (utcnow() - timedelta(hours=30)).replace(microsecond=0)
    create_organization([1], expiry)

    await interval_events.notifications_reconcile_tick()

    assert NotificationModel.select().where(
        NotificationModel.kind == NotificationKindChoices.KIND_ORG_BLOCK.value).count() == 0
