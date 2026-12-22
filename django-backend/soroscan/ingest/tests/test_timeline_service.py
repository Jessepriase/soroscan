from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from soroscan.ingest.services.timeline import (
    build_timeline,
    clamp_group_limit,
    floor_bucket_start,
    normalize_time_window,
    resolve_tz,
)

from .factories import ContractEventFactory, TrackedContractFactory, UserFactory


@pytest.mark.django_db
class TestTimelineService:
    def test_group_limit_is_clamped(self):
        assert clamp_group_limit(0) == 1
        assert clamp_group_limit(2000) == 1000

    def test_groups_events_into_five_minute_buckets(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user)

        ContractEventFactory(
            contract=contract,
            event_type="transfer",
            timestamp=timezone.make_aware(datetime(2024, 2, 19, 20, 1, 0), UTC),
            ledger=2000,
            event_index=0,
        )
        ContractEventFactory(
            contract=contract,
            event_type="transfer",
            timestamp=timezone.make_aware(datetime(2024, 2, 19, 20, 4, 0), UTC),
            ledger=2001,
            event_index=0,
        )
        ContractEventFactory(
            contract=contract,
            event_type="approve",
            timestamp=timezone.make_aware(datetime(2024, 2, 19, 20, 6, 0), UTC),
            ledger=2002,
            event_index=0,
        )

        timeline = build_timeline(
            contract_id=contract.contract_id,
            bucket_seconds=300,
            event_types=None,
            since=timezone.make_aware(datetime(2024, 2, 19, 20, 0, 0), UTC),
            until=timezone.make_aware(datetime(2024, 2, 19, 20, 10, 0), UTC),
            timezone_name="UTC",
            include_events=True,
        )

        assert timeline.total_events == 3
        assert len(timeline.groups) == 2
        assert timeline.groups[0].event_count == 1
        assert timeline.groups[0].event_type_counts[0].event_type == "approve"
        assert timeline.groups[1].event_count == 2
        assert timeline.groups[1].event_type_counts[0].event_type == "transfer"

    def test_filters_by_event_type(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user)
        current_time = timezone.now()

        ContractEventFactory(contract=contract, event_type="transfer", timestamp=current_time)
        ContractEventFactory(contract=contract, event_type="burn", timestamp=current_time)

        timeline = build_timeline(
            contract_id=contract.contract_id,
            bucket_seconds=1800,
            event_types=["transfer"],
            since=None,
            until=None,
            timezone_name="UTC",
            include_events=True,
        )

        assert timeline.total_events == 1
        assert len(timeline.groups) == 1
        assert timeline.groups[0].event_type_counts[0].event_type == "transfer"

    def test_include_events_false_returns_empty_event_lists(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user)
        ContractEventFactory(
            contract=contract,
            event_type="transfer",
            timestamp=timezone.now(),
        )

        timeline = build_timeline(
            contract_id=contract.contract_id,
            bucket_seconds=3600,
            event_types=None,
            since=None,
            until=None,
            timezone_name="UTC",
            include_events=False,
        )

        assert timeline.total_events == 1
        assert timeline.groups[0].events == []

    def test_invalid_timezone_raises_error(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user)

        with pytest.raises(ValueError, match="Unsupported timezone"):
            build_timeline(
                contract_id=contract.contract_id,
                bucket_seconds=3600,
                event_types=None,
                since=None,
                until=None,
                timezone_name="Invalid/Timezone",
                include_events=False,
            )

    def test_since_after_until_raises_error(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user)

        with pytest.raises(ValueError, match="'since' must be before or equal to 'until'"):
            build_timeline(
                contract_id=contract.contract_id,
                bucket_seconds=3600,
                event_types=None,
                since=timezone.now(),
                until=timezone.now() - timezone.timedelta(hours=1),
                timezone_name="UTC",
                include_events=False,
            )


NY = ZoneInfo("America/New_York")


def _floor(ts, seconds, tz=UTC):
    return floor_bucket_start(timestamp=ts, bucket_seconds=seconds, selected_timezone=tz)


class TestResolveTz:
    def test_utc(self):
        assert resolve_tz("UTC") == ZoneInfo("UTC")

    def test_valid_iana_name(self):
        tz = resolve_tz("America/New_York")
        assert isinstance(tz, ZoneInfo)
        assert tz.key == "America/New_York"

    def test_unknown_name_raises_value_error(self):
        with pytest.raises(ValueError, match="Unsupported timezone: Mars/Olympus"):
            resolve_tz("Mars/Olympus")


class TestFloorBucketStartUtc:
    ts = datetime(2024, 5, 15, 13, 47, 29, 123456, tzinfo=UTC)

    def test_minute_bucket(self):
        assert _floor(self.ts, 60) == datetime(2024, 5, 15, 13, 47, tzinfo=UTC)

    def test_five_minute_bucket(self):
        assert _floor(self.ts, 300) == datetime(2024, 5, 15, 13, 45, tzinfo=UTC)

    def test_hour_bucket(self):
        assert _floor(self.ts, 3600) == datetime(2024, 5, 15, 13, 0, tzinfo=UTC)

    def test_day_bucket(self):
        assert _floor(self.ts, 86_400) == datetime(2024, 5, 15, tzinfo=UTC)

    def test_exact_boundary_is_unchanged(self):
        boundary = datetime(2024, 5, 15, 13, 0, tzinfo=UTC)
        assert _floor(boundary, 3600) == boundary

    def test_naive_timestamp_is_treated_as_utc(self):
        assert _floor(datetime(2024, 5, 15, 13, 47), 3600) == datetime(2024, 5, 15, 13, tzinfo=UTC)

    def test_non_utc_zone_uses_local_wall_clock(self):
        # 13:47 UTC is 09:47 EDT; a day bucket starts at local midnight (04:00 UTC).
        floored = _floor(self.ts, 86_400, NY)
        assert floored.astimezone(UTC) == datetime(2024, 5, 15, 4, 0, tzinfo=UTC)

    def test_half_hour_offset_zone(self):
        # Asia/Kolkata is UTC+05:30: 13:47 UTC is 19:17 local -> 19:00 local.
        floored = _floor(self.ts, 3600, ZoneInfo("Asia/Kolkata"))
        assert floored.astimezone(UTC) == datetime(2024, 5, 15, 13, 30, tzinfo=UTC)


class TestFloorBucketStartDst:
    """America/New_York: 2024-03-10 02:00 EST jumps to 03:00 EDT (23h day);
    2024-11-03 02:00 EDT falls back to 01:00 EST (25h day)."""

    def test_spring_forward_day_bucket_starts_at_local_midnight_and_lasts_23h(self):
        before = _floor(datetime(2024, 3, 10, 12, 0, tzinfo=UTC), 86_400, NY)  # 08:00 EDT
        next_day = _floor(datetime(2024, 3, 11, 12, 0, tzinfo=UTC), 86_400, NY)
        assert before.astimezone(UTC) == datetime(2024, 3, 10, 5, 0, tzinfo=UTC)  # 00:00 EST
        assert next_day.astimezone(UTC) == datetime(2024, 3, 11, 4, 0, tzinfo=UTC)  # 00:00 EDT
        assert next_day.astimezone(UTC) - before.astimezone(UTC) == timedelta(hours=23)  # elapsed time, not 24h wall clock

    def test_spring_forward_hour_buckets_around_the_gap(self):
        # 06:59 UTC = 01:59 EST; 07:00 UTC = 03:00 EDT (02:xx does not exist).
        last_before = _floor(datetime(2024, 3, 10, 6, 59, tzinfo=UTC), 3600, NY)
        first_after = _floor(datetime(2024, 3, 10, 7, 30, tzinfo=UTC), 3600, NY)
        assert (last_before.hour, last_before.minute) == (1, 0)
        assert (first_after.hour, first_after.minute) == (3, 0)
        assert first_after.astimezone(UTC) - last_before.astimezone(UTC) == timedelta(hours=1)

    def test_fall_back_day_bucket_lasts_25h(self):
        start = _floor(datetime(2024, 11, 3, 12, 0, tzinfo=UTC), 86_400, NY)  # 07:00 EST
        next_day = _floor(datetime(2024, 11, 4, 12, 0, tzinfo=UTC), 86_400, NY)
        assert start.astimezone(UTC) == datetime(2024, 11, 3, 4, 0, tzinfo=UTC)  # 00:00 EDT
        assert next_day.astimezone(UTC) == datetime(2024, 11, 4, 5, 0, tzinfo=UTC)  # 00:00 EST
        assert next_day.astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=25)

    def test_fall_back_repeated_hour_maps_to_two_distinct_instants(self):
        first = _floor(datetime(2024, 11, 3, 5, 30, tzinfo=UTC), 3600, NY)  # 01:30 EDT
        second = _floor(datetime(2024, 11, 3, 6, 30, tzinfo=UTC), 3600, NY)  # 01:30 EST
        assert first.astimezone(UTC) == datetime(2024, 11, 3, 5, 0, tzinfo=UTC)
        assert second.astimezone(UTC) == datetime(2024, 11, 3, 6, 0, tzinfo=UTC)
        assert first.hour == second.hour == 1  # same wall clock, different instants


class TestNormalizeTimeWindow:
    now = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)

    def test_missing_both_defaults_to_last_24h(self):
        with patch.object(timezone, "now", return_value=self.now):
            since, until = normalize_time_window(None, None)
        assert until == self.now
        assert since == self.now - timedelta(hours=24)

    def test_missing_since_defaults_to_24h_before_until(self):
        until = datetime(2024, 1, 10, 6, 0, tzinfo=UTC)
        since, normalized_until = normalize_time_window(None, until)
        assert normalized_until == until
        assert since == until - timedelta(hours=24)

    def test_missing_until_defaults_to_now(self):
        since = datetime(2024, 5, 31, tzinfo=UTC)
        with patch.object(timezone, "now", return_value=self.now):
            normalized_since, until = normalize_time_window(since, None)
        assert (normalized_since, until) == (since, self.now)

    def test_since_after_until_raises(self):
        with pytest.raises(ValueError, match="'since' must be before or equal to 'until'"):
            normalize_time_window(
                datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)
            )

    def test_equal_bounds_are_allowed(self):
        point = datetime(2024, 1, 1, tzinfo=UTC)
        assert normalize_time_window(point, point) == (point, point)

    def test_naive_datetimes_become_utc_aware(self):
        since, until = normalize_time_window(datetime(2024, 1, 1), datetime(2024, 1, 2))
        assert since == datetime(2024, 1, 1, tzinfo=UTC)
        assert until == datetime(2024, 1, 2, tzinfo=UTC)
        assert since.utcoffset() == timedelta(0) and until.utcoffset() == timedelta(0)

    def test_aware_datetimes_keep_their_zone(self):
        aware = datetime(2024, 1, 1, 9, tzinfo=NY)
        since, until = normalize_time_window(aware, aware + timedelta(hours=1))
        assert since == aware and since.tzinfo is NY

    def test_mixed_naive_and_aware_are_compared_as_utc(self):
        since, until = normalize_time_window(
            datetime(2024, 1, 1, 12), datetime(2024, 1, 1, 12, tzinfo=NY)  # 17:00 UTC
        )
        assert until - since == timedelta(hours=5)
