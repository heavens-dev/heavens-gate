from datetime import timedelta

import pytest

from core.db.db_works import NotificationRepository
from core.db.enums import NotificationKindChoices, NotificationStatusChoices
from core.db.model_serializer import Notification
from core.db.models import NotificationModel, UserModel
from core.utils.date_utils import utcnow


@pytest.fixture(autouse=True)
def notification_subjects(db):
    UserModel.create(user_id=1, name="u1")
    UserModel.create(user_id=2, name="u2")


def test_add_notification_fills_fire_at_and_normalizes(db):
    expiry = utcnow() + timedelta(days=30)
    notification = NotificationRepository.add_notification(
        NotificationKindChoices.KIND_WARNING, 1, expiry, 3)
    assert notification.fire_at == expiry.replace(microsecond=0) - timedelta(days=3)
    assert notification.status == NotificationStatusChoices.STATUS_PENDING


def test_add_notification_is_idempotent(db):
    expiry = utcnow() + timedelta(days=30)
    NotificationRepository.add_notification(NotificationKindChoices.KIND_WARNING, 1, expiry, 3)
    NotificationRepository.add_notification(NotificationKindChoices.KIND_WARNING, 1, expiry, 3)
    assert NotificationModel.select().count() == 1


def test_add_notification_microseconds_do_not_split_rows(db):
    expiry = utcnow() + timedelta(days=30)
    NotificationRepository.add_notification(NotificationKindChoices.KIND_WARNING, 1, expiry, 3)
    NotificationRepository.add_notification(
        NotificationKindChoices.KIND_WARNING, 1, expiry + timedelta(microseconds=5), 3)
    assert NotificationModel.select().count() == 1


def test_plan_creates_row_per_threshold(db):
    expiry = utcnow().replace(microsecond=0) + timedelta(days=30)
    NotificationRepository.plan_expiry_notifications(
        NotificationKindChoices.KIND_WARNING, 1, expiry, (3, 1))
    rows = list(NotificationModel.select())
    assert sorted(r.threshold for r in rows) == [1, 3]
    assert all(r.fire_at == expiry - timedelta(days=r.threshold) for r in rows)


def test_claim_transitions_pending_to_sent(db):
    expiry = utcnow() + timedelta(days=30)
    notification = NotificationRepository.add_notification(
        NotificationKindChoices.KIND_WARNING, 1, expiry, 3)
    assert NotificationRepository.claim_notification(notification) is True
    assert NotificationRepository.claim_notification(notification) is False


def test_skip_stale_marks_mismatched_pending_only(db):
    expiry = utcnow().replace(microsecond=0) + timedelta(days=30)
    NotificationRepository.plan_expiry_notifications(NotificationKindChoices.KIND_WARNING, 1, expiry, (3,))
    NotificationRepository.plan_expiry_notifications(
        NotificationKindChoices.KIND_WARNING, 1, expiry + timedelta(days=30), (3,))
    kinds = (NotificationKindChoices.KIND_WARNING,)
    assert NotificationRepository.skip_stale_notifications(1, expiry + timedelta(days=30), kinds) == 1
    statuses = {r.expiry_date: r.status for r in NotificationModel.select()}
    assert statuses[expiry] == NotificationStatusChoices.STATUS_SKIPPED.value
    assert statuses[expiry + timedelta(days=30)] == NotificationStatusChoices.STATUS_PENDING.value


def test_skip_stale_scoped_by_kind(db):
    personal = utcnow().replace(microsecond=0) + timedelta(days=30)
    org = personal + timedelta(days=15)
    NotificationRepository.plan_expiry_notifications(NotificationKindChoices.KIND_WARNING, 1, personal, (3,))
    NotificationRepository.plan_expiry_notifications(NotificationKindChoices.KIND_ORG_WARNING, 1, org, (7,))
    NotificationRepository.skip_stale_notifications(
        1, personal + timedelta(days=30), (NotificationKindChoices.KIND_WARNING,))
    statuses = {r.kind: r.status for r in NotificationModel.select()}
    assert statuses[NotificationKindChoices.KIND_WARNING.value] == NotificationStatusChoices.STATUS_SKIPPED.value
    assert statuses[NotificationKindChoices.KIND_ORG_WARNING.value] == NotificationStatusChoices.STATUS_PENDING.value


def test_select_due_returns_only_due_pending(db):
    now = utcnow().replace(microsecond=0)
    expiry = now + timedelta(days=30)
    NotificationModel.create(kind=NotificationKindChoices.KIND_WARNING.value, subject_id=1,
                             threshold=3, expiry_date=expiry, fire_at=now + timedelta(hours=1))
    NotificationModel.create(kind=NotificationKindChoices.KIND_WARNING.value, subject_id=2,
                             threshold=1, expiry_date=expiry, fire_at=now - timedelta(hours=1))
    due = NotificationRepository.select_due_notifications(now)
    assert [row.subject_id for row in due] == [2]


def test_skip_overdue_marks_only_old_pending(db):
    now = utcnow().replace(microsecond=0)
    expiry = now + timedelta(days=30)
    NotificationModel.create(kind=NotificationKindChoices.KIND_WARNING.value, subject_id=1,
                             threshold=1, expiry_date=expiry, fire_at=now - timedelta(hours=30))
    NotificationModel.create(kind=NotificationKindChoices.KIND_WARNING.value, subject_id=2,
                             threshold=1, expiry_date=expiry, fire_at=now - timedelta(hours=2))
    assert NotificationRepository.skip_overdue_notifications(now, timedelta(hours=24)) == 1
    statuses = {Notification.model_validate(row).subject_id: row.status for row in NotificationModel.select()}
    assert statuses[1] == NotificationStatusChoices.STATUS_SKIPPED.value
    assert statuses[2] == NotificationStatusChoices.STATUS_PENDING.value
