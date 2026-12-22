"""
Tests for IngestRateThrottle, GraphQLRateThrottle, DBExplainThrottle,
RateLimitHeaderMixin, GraphQLRateLimitExtension and the GraphQL IsSuperuser
permission (issue #2153).

Throttles are exercised directly (like test_endpoint_throttles.py) with a
dedicated LocMemCache so state never leaks between tests or modules.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APIClient, APIRequestFactory

from soroscan.graphql_extensions import (
    IsAuthenticated,
    IsStaff,
    IsSuperuser,
)
from soroscan.ingest.schema import schema
from soroscan.ingest.tests.factories import TrackedContractFactory, UserFactory
from soroscan.throttles import (
    HEADER_LIMIT,
    HEADER_REMAINING,
    HEADER_RESET,
    DBExplainThrottle,
    GraphQLRateThrottle,
    IngestRateThrottle,
)


@pytest.fixture(autouse=True)
def isolated_cache():
    with override_settings(
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                "LOCATION": "throttles-2153-isolated",
            }
        }
    ):
        cache.clear()
        yield
        cache.clear()


def _request(user=None, ip="10.0.0.1"):
    request = APIRequestFactory().post("/x/", REMOTE_ADDR=ip)
    request.user = user if user is not None else AnonymousUser()
    return request


def _with_rate(throttle_cls, rate):
    """Patch the class-level rate table (DRF reads it at class-definition time,
    so override_settings alone cannot change it)."""
    return patch.object(throttle_cls, "THROTTLE_RATES", {throttle_cls.scope: rate})


# ---------------------------------------------------------------------------
# Throttle classes: scope, rate source, allow / deny, identity
# ---------------------------------------------------------------------------

THROTTLES = [
    (IngestRateThrottle, "ingest"),
    (GraphQLRateThrottle, "graphql"),
    (DBExplainThrottle, "db_explain"),
]


@pytest.mark.parametrize("throttle_cls,scope", THROTTLES)
class TestThrottleClasses:
    def test_scope(self, throttle_cls, scope):
        assert throttle_cls.scope == scope

    def test_rate_comes_from_throttle_rates(self, throttle_cls, scope):
        with _with_rate(throttle_cls, "7/minute"):
            throttle = throttle_cls()
            assert throttle.rate == "7/minute"
            assert (throttle.num_requests, throttle.duration) == (7, 60)

    def test_rate_override_changes_limit(self, throttle_cls, scope):
        with _with_rate(throttle_cls, "1/hour"):
            assert throttle_cls().parse_rate(throttle_cls().rate) == (1, 3600)
        with _with_rate(throttle_cls, "5/second"):
            assert throttle_cls().parse_rate(throttle_cls().rate) == (5, 1)

    def test_missing_rate_raises_improperly_configured(self, throttle_cls, scope):
        from django.core.exceptions import ImproperlyConfigured

        with patch.object(throttle_cls, "THROTTLE_RATES", {}):
            with pytest.raises(ImproperlyConfigured):
                throttle_cls()

    def test_allows_within_limit_and_denies_after(self, throttle_cls, scope):
        with _with_rate(throttle_cls, "2/hour"):
            request = _request(ip="10.0.0.9")
            assert throttle_cls().allow_request(request, None) is True
            assert throttle_cls().allow_request(request, None) is True
            assert not throttle_cls().allow_request(request, None)

    def test_denied_throttle_reports_wait(self, throttle_cls, scope):
        with _with_rate(throttle_cls, "1/hour"):
            request = _request()
            throttle_cls().allow_request(request, None)
            blocked = throttle_cls()
            assert not blocked.allow_request(request, None)
            assert 0 < blocked.wait() <= 3600

    def test_anonymous_clients_are_limited_per_ip(self, throttle_cls, scope):
        with _with_rate(throttle_cls, "1/hour"):
            assert throttle_cls().allow_request(_request(ip="1.1.1.1"), None)
            assert not throttle_cls().allow_request(_request(ip="1.1.1.1"), None)
            assert throttle_cls().allow_request(_request(ip="2.2.2.2"), None)

    def test_authenticated_users_are_limited_per_user_not_ip(self, throttle_cls, scope, db):
        alice = UserFactory()
        bob = UserFactory()
        with _with_rate(throttle_cls, "1/hour"):
            assert throttle_cls().allow_request(_request(alice, ip="3.3.3.3"), None)
            # Same user from another IP shares the bucket.
            assert not throttle_cls().allow_request(_request(alice, ip="4.4.4.4"), None)
            # Different user from the same IP has a separate bucket.
            assert throttle_cls().allow_request(_request(bob, ip="3.3.3.3"), None)

    def test_cache_key_contains_scope_and_identity(self, throttle_cls, scope, db):
        user = UserFactory()
        with _with_rate(throttle_cls, "1/hour"):
            key = throttle_cls().get_cache_key(_request(user), None)
            assert key == f"throttle_{scope}_{user.pk}"
            anon_key = throttle_cls().get_cache_key(_request(ip="5.5.5.5"), None)
            assert anon_key == f"throttle_{scope}_5.5.5.5"

    def test_scopes_do_not_share_buckets(self, throttle_cls, scope):
        others = [c for c, _ in THROTTLES if c is not throttle_cls]
        with _with_rate(throttle_cls, "1/hour"), _with_rate(others[0], "1/hour"):
            request = _request(ip="6.6.6.6")
            assert throttle_cls().allow_request(request, None)
            assert others[0]().allow_request(request, None)


# ---------------------------------------------------------------------------
# IngestRateThrottle on the real record endpoints
# ---------------------------------------------------------------------------

from stellar_sdk.strkey import StrKey

INGEST_ENDPOINT_BODY = {
    "contract_id": StrKey.encode_contract(bytes(range(32))),
    "event_type": "swap",
    "payload_hash": "ab" * 32,
}


@pytest.mark.django_db
class TestIngestThrottleOnRecordEndpoint:
    url = "/api/ingest/record/"

    @pytest.fixture
    def client(self):
        client = APIClient()
        client.force_authenticate(user=UserFactory())
        return client

    @pytest.fixture(autouse=True)
    def fake_soroban(self):
        result = SimpleNamespace(success=True, tx_hash="abc123", status="PENDING", error=None)
        with patch("soroscan.ingest.views.SorobanClient") as cls:
            cls.return_value.record_event.return_value = result
            yield cls

    def test_request_within_limit_is_accepted(self, client):
        with _with_rate(IngestRateThrottle, "2/hour"):
            response = client.post(self.url, INGEST_ENDPOINT_BODY, format="json")
        assert response.status_code == 202
        assert response.json()["tx_hash"] == "abc123"

    def test_request_over_limit_is_429_and_never_reaches_soroban(self, client, fake_soroban):
        with _with_rate(IngestRateThrottle, "2/hour"):
            statuses = [
                client.post(self.url, INGEST_ENDPOINT_BODY, format="json").status_code
                for _ in range(3)
            ]
        assert statuses == [202, 202, 429]
        assert fake_soroban.return_value.record_event.call_count == 2

    def test_throttled_response_has_retry_after(self, client):
        with _with_rate(IngestRateThrottle, "1/hour"):
            client.post(self.url, INGEST_ENDPOINT_BODY, format="json")
            response = client.post(self.url, INGEST_ENDPOINT_BODY, format="json")
        assert response.status_code == 429
        assert int(response["Retry-After"]) > 0

    def test_unauthenticated_request_is_rejected_before_ingest(self, fake_soroban):
        with _with_rate(IngestRateThrottle, "100/hour"):
            response = APIClient().post(self.url, INGEST_ENDPOINT_BODY, format="json")
        assert response.status_code in (401, 403)
        fake_soroban.return_value.record_event.assert_not_called()

    def test_limit_is_per_user(self, client):
        other = APIClient()
        other.force_authenticate(user=UserFactory())
        with _with_rate(IngestRateThrottle, "1/hour"):
            assert client.post(self.url, INGEST_ENDPOINT_BODY, format="json").status_code == 202
            assert client.post(self.url, INGEST_ENDPOINT_BODY, format="json").status_code == 429
            assert other.post(self.url, INGEST_ENDPOINT_BODY, format="json").status_code == 202

    def test_structured_and_indexer_endpoints_share_the_ingest_bucket(self, client):
        with _with_rate(IngestRateThrottle, "1/hour"):
            first = client.post(self.url, INGEST_ENDPOINT_BODY, format="json")
            second = client.post("/api/ingest/record/structured/", {}, format="json")
        assert first.status_code == 202
        assert second.status_code == 429


# ---------------------------------------------------------------------------
# DBExplainThrottle on the staff-only explain endpoint
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestDBExplainThrottleOnEndpoint:
    url = "/api/admin/db/explain/"

    def test_endpoint_returns_429_after_limit(self):
        client = APIClient()
        client.force_authenticate(user=UserFactory(is_staff=True))
        with _with_rate(DBExplainThrottle, "1/minute"):
            first = client.post(self.url, {}, format="json")
            second = client.post(self.url, {}, format="json")
        assert first.status_code == 400  # allowed through; empty query rejected
        assert second.status_code == 429


# ---------------------------------------------------------------------------
# RateLimitHeaderMixin
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("throttle_cls", [IngestRateThrottle, GraphQLRateThrottle])
class TestRateLimitHeaders:
    def test_header_names(self, throttle_cls):
        assert (HEADER_LIMIT, HEADER_REMAINING, HEADER_RESET) == (
            "RateLimit-Limit",
            "RateLimit-Remaining",
            "RateLimit-Reset",
        )

    def test_headers_on_allowed_request(self, throttle_cls):
        with _with_rate(throttle_cls, "3/hour"), patch.object(throttle_cls, "timer", staticmethod(lambda: 1_000_000.0)):
            request = _request()
            assert throttle_cls().allow_request(request, None)
        headers = request._throttle_headers
        assert headers[HEADER_LIMIT] == "3"
        assert headers[HEADER_REMAINING] == "2"
        assert headers[HEADER_RESET] == str(1_000_000 + 3600)

    def test_remaining_counts_down(self, throttle_cls):
        with _with_rate(throttle_cls, "3/hour"):
            remaining = []
            for _ in range(3):
                request = _request()
                throttle_cls().allow_request(request, None)
                remaining.append(request._throttle_headers[HEADER_REMAINING])
        assert remaining == ["2", "1", "0"]

    def test_headers_on_throttled_request(self, throttle_cls):
        with _with_rate(throttle_cls, "1/hour"):
            throttle_cls().allow_request(_request(), None)
            request = _request()
            assert not throttle_cls().allow_request(request, None)
        headers = request._throttle_headers
        assert headers[HEADER_LIMIT] == "1"
        assert headers[HEADER_REMAINING] == "0"
        assert int(headers[HEADER_RESET]) > 0

    def test_existing_higher_priority_headers_are_not_overwritten(self, throttle_cls):
        with _with_rate(throttle_cls, "3/hour"):
            request = _request()
            request._throttle_headers = {HEADER_LIMIT: "99", HEADER_REMAINING: "98", HEADER_RESET: "1"}
            throttle_cls().allow_request(request, None)
        assert request._throttle_headers == {HEADER_LIMIT: "99", HEADER_REMAINING: "98", HEADER_RESET: "1"}

    def test_header_failure_never_breaks_the_request(self, throttle_cls):
        with _with_rate(throttle_cls, "3/hour"):
            request = _request()
            request._throttle_headers = MagicMock()
            request._throttle_headers.__contains__ = MagicMock(side_effect=RuntimeError("boom"))
            assert throttle_cls().allow_request(request, None)


def test_db_explain_throttle_does_not_set_headers():
    with _with_rate(DBExplainThrottle, "5/hour"):
        request = _request()
        DBExplainThrottle().allow_request(request, None)
    assert not hasattr(request, "_throttle_headers")


# ---------------------------------------------------------------------------
# GraphQLRateLimitExtension (real cache, real schema execution)
# ---------------------------------------------------------------------------

class TestGraphQLRateLimitExtension:
    query = "{ __typename }"

    def _context(self, ip="192.0.2.1"):
        request = MagicMock()
        request.META = {"REMOTE_ADDR": ip}
        return {"request": request}

    def _run(self, ip="192.0.2.1"):
        return schema.execute_sync(self.query, context_value=self._context(ip))

    def test_requests_within_limit_succeed(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "3/minute"
        for _ in range(3):
            result = self._run()
            assert result.errors is None
            assert result.data == {"__typename": "Query"}
        assert cache.get("gql_ratelimit:192.0.2.1") == 3

    def test_request_over_limit_is_rejected_with_graphql_error(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "2/minute"
        assert self._run().errors is None
        assert self._run().errors is None
        result = self._run()
        assert result.data is None
        assert result.errors is not None and len(result.errors) == 1
        assert "Rate limit exceeded" in result.errors[0].message
        # Rejected requests do not consume additional quota.
        assert cache.get("gql_ratelimit:192.0.2.1") == 2

    def test_limit_is_per_ip(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "1/minute"
        assert self._run("198.51.100.1").errors is None
        assert self._run("198.51.100.1").errors is not None
        assert self._run("198.51.100.2").errors is None

    def test_window_expires_with_cache_ttl(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "1/minute"
        assert self._run().errors is None
        assert self._run().errors is not None
        cache.delete("gql_ratelimit:192.0.2.1")  # simulates TTL expiry
        assert self._run().errors is None

    def test_counter_uses_period_as_ttl(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "5/hour"
        with patch("soroscan.graphql_extensions.cache.add", wraps=cache.add) as add:
            self._run()
        add.assert_called_once_with("gql_ratelimit:192.0.2.1", 1, timeout=3600)

    def test_no_context_is_not_limited(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "1/minute"
        for _ in range(3):
            assert schema.execute_sync(self.query).errors is None

    def test_unparseable_rate_fails_open(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "garbage"
        for _ in range(3):
            assert self._run().errors is None

    def test_asgi_request_uses_peer_address_not_forwarded_header(self, settings):
        settings.RATE_LIMIT_GRAPHQL = "1/minute"

        def asgi_request(forwarded):
            return SimpleNamespace(
                scope={"client": ("203.0.113.7", 1234)},
                headers={"x-forwarded-for": forwarded},
            )

        first = schema.execute_sync(self.query, context_value={"request": asgi_request("1.1.1.1")})
        second = schema.execute_sync(self.query, context_value={"request": asgi_request("2.2.2.2")})
        assert first.errors is None
        assert second.errors is not None  # spoofed header did not evade the limit


# ---------------------------------------------------------------------------
# GraphQL permission classes: IsSuperuser must require superuser, not staff
# ---------------------------------------------------------------------------

def _info(user):
    request = SimpleNamespace(user=user) if user is not None else SimpleNamespace()
    return SimpleNamespace(context=SimpleNamespace(request=request))


@pytest.mark.django_db
class TestIsSuperuser:
    def test_anonymous_denied(self):
        assert IsSuperuser().has_permission(_info(AnonymousUser())) is False

    def test_missing_request_denied(self):
        assert IsSuperuser().has_permission(SimpleNamespace(context=None)) is False
        assert IsSuperuser().has_permission(_info(None)) is False

    def test_regular_user_denied(self):
        user = User.objects.create_user("regular", password="x")
        assert IsSuperuser().has_permission(_info(user)) is False

    def test_staff_non_superuser_denied(self):
        staff = User.objects.create_user("staffer", password="x", is_staff=True)
        assert IsStaff().has_permission(_info(staff)) is True  # staff passes IsStaff...
        assert IsSuperuser().has_permission(_info(staff)) is False  # ...but not IsSuperuser

    def test_superuser_allowed(self):
        admin = User.objects.create_superuser("root", "root@example.com", "x")
        assert IsSuperuser().has_permission(_info(admin)) is True

    def test_superuser_flag_alone_is_enough(self):
        user = User.objects.create_user("su_only", password="x", is_superuser=True, is_staff=False)
        assert IsSuperuser().has_permission(_info(user)) is True

    def test_inactive_authenticated_check_is_unaffected_by_is_authenticated_mixin(self):
        user = User.objects.create_user("plain", password="x")
        assert IsAuthenticated().has_permission(_info(user)) is True
        assert IsSuperuser().has_permission(_info(user)) is False
