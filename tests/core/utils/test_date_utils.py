import datetime

from core.db.models import UserModel
from core.utils.date_utils import (MSK, MSK_DATETIME_SECONDS_FORMAT, UTC,
                                   fmt_msk_date, fmt_msk_datetime, to_msk,
                                   utcnow)


class TestUtcnow:
    def test_returns_naive_datetime(self):
        assert utcnow().tzinfo is None

    def test_close_to_current_utc_time(self):
        before = datetime.datetime.now(UTC).replace(tzinfo=None)
        value = utcnow()
        after = datetime.datetime.now(UTC).replace(tzinfo=None)

        assert before <= value <= after
        assert (value - before).total_seconds() < 2


class TestToMsk:
    def test_shifts_by_three_hours(self):
        value = datetime.datetime(2026, 11, 19, 12, 0)
        result = to_msk(value)

        assert result == datetime.datetime(2026, 11, 19, 15, 0, tzinfo=MSK)
        assert result.utcoffset() == datetime.timedelta(hours=3)

    def test_crosses_day_boundary(self):
        value = datetime.datetime(2026, 11, 19, 21, 0)
        result = to_msk(value)

        assert result.date() == datetime.date(2026, 11, 20)
        assert result.time() == datetime.time(0, 0)


class TestFmtMskDate:
    def test_formats_in_msk(self):
        value = datetime.datetime(2026, 11, 19, 21, 0)

        assert fmt_msk_date(value) == "20.11.2026"

    def test_returns_empty_string_for_none(self):
        assert fmt_msk_date(None) == ""


class TestFmtMskDatetime:
    def test_formats_in_msk(self):
        value = datetime.datetime(2026, 11, 19, 21, 30)

        assert fmt_msk_datetime(value) == "20.11.2026 00:30"

    def test_formats_with_custom_format(self):
        value = datetime.datetime(2026, 11, 19, 21, 30, 45)

        assert fmt_msk_datetime(value, MSK_DATETIME_SECONDS_FORMAT) == "20.11.2026 00:30:45"

    def test_returns_empty_string_for_none(self):
        assert fmt_msk_datetime(None) == ""


class TestDateTimeFieldRoundTrip:
    def test_stores_naive_utc_and_returns_datetime(self, db):
        registered_at = datetime.datetime(2026, 11, 19, 21, 0, 0, 123456)

        UserModel.create(user_id="42", name="test_user", registered_at=registered_at)
        stored = UserModel.get_by_id("42").registered_at

        assert isinstance(stored, datetime.datetime)
        assert stored.tzinfo is None
        assert stored == registered_at

    def test_default_is_naive_utc(self, db):
        before = utcnow()

        UserModel.create(user_id="43", name="test_user")
        stored = UserModel.get_by_id("43").registered_at

        after = utcnow()

        assert stored.tzinfo is None
        assert before <= stored <= after
