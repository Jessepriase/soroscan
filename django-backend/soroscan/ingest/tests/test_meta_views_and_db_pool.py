"""
Tests for version_view, db_pool_stats_view / db_pool_emit_metrics_view
permissions, get_pool_config and emit_db_pool_metrics_task (issue #2152).

No real connection pool or Prometheus exporter is used.
"""
from unittest.mock import MagicMock, patch

import pytest
from django.urls import reverse
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from soroscan.meta_views import db_pool_emit_metrics_view

from soroscan.db_pool import calculate_pool_limits, get_pool_config
from soroscan.ingest.tasks import emit_db_pool_metrics_task
from soroscan.ingest.tests.factories import UserFactory

POOL_ENV_VARS = [
    "WEB_CONCURRENCY",
    "DB_CONNECTIONS_PER_WORKER",
    "DB_POOL_MIN_SIZE",
    "DB_POOL_HARD_LIMIT",
    "CONN_MAX_AGE",
    "DB_STATEMENT_TIMEOUT_MS",
    "DB_POOL_IDLE_TIMEOUT_MS",
    "GIT_COMMIT_SHA",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in POOL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------------------
# version_view
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestVersionView:
    url = "/api/version/"

    def test_returns_version_and_commit(self, settings, monkeypatch):
        settings.SOFTWARE_VERSION = "9.8.7"
        monkeypatch.setenv("GIT_COMMIT_SHA", "deadbeef")
        response = APIClient().get(self.url)
        assert response.status_code == 200
        assert response.data == {"version": "9.8.7", "commit": "deadbeef"}

    def test_commit_defaults_to_empty_string(self, settings):
        settings.SOFTWARE_VERSION = "1.2.3"
        assert APIClient().get(self.url).json() == {"version": "1.2.3", "commit": ""}

    def test_is_public(self):
        assert APIClient().get(self.url).status_code == 200


# ---------------------------------------------------------------------------
# Permissions: the two views use the same rule (authenticated + is_staff)
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestDbPoolPermissions:
    @pytest.fixture
    def emit(self):
        with patch("soroscan.meta_views.emit_pool_metrics") as emit:
            yield emit

    def _client(self, user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user=user)
        return client

    @staticmethod
    def _emit_call(user=None, method="post"):
        # urls_test (the test URLconf mirror) does not mount this route, so
        # call the view directly.
        request = getattr(APIRequestFactory(), method)("/api/meta/db-pool/emit-metrics/")
        if user is not None:
            force_authenticate(request, user=user)
        return db_pool_emit_metrics_view(request)

    def test_stats_anonymous_denied(self):
        assert self._client().get(reverse("db-pool-stats")).status_code in (401, 403)

    def test_stats_regular_user_forbidden(self):
        response = self._client(UserFactory()).get(reverse("db-pool-stats"))
        assert response.status_code == 403
        assert response.data["detail"] == "Admin access required."

    def test_stats_staff_gets_summary_shape(self):
        response = self._client(UserFactory(is_staff=True)).get(reverse("db-pool-stats"))
        assert response.status_code == 200
        assert set(response.data) == {"total", "active", "idle", "wait_queue"}

    def test_stats_staff_with_details_gets_live_and_config(self, monkeypatch):
        monkeypatch.setattr(
            "soroscan.meta_views.DB_POOL_SETTINGS",
            {"_pool_min": 2, "_pool_max": 16, "_conn_max_age": 60, "_statement_timeout_ms": 30000},
        )
        response = self._client(UserFactory(is_staff=True)).get(
            reverse("db-pool-stats"), {"details": "true"}
        )
        body = response.data
        assert response.status_code == 200
        assert set(body) == {"live", "config"}
        assert set(body["live"]) == {
            "total", "active", "idle", "wait_queue",
            "idle_in_transaction", "longest_active_query_seconds",
        }
        assert body["config"] == {
            "pool_min": 2, "pool_max": 16, "conn_max_age": 60, "statement_timeout_ms": 30000,
        }

    def test_emit_anonymous_denied(self, emit):
        assert self._emit_call().status_code in (401, 403)
        emit.assert_not_called()

    def test_emit_regular_user_forbidden(self, emit):
        response = self._emit_call(UserFactory())
        assert response.status_code == 403
        emit.assert_not_called()

    def test_emit_staff_triggers_metrics(self, emit):
        response = self._emit_call(UserFactory(is_staff=True))
        assert response.status_code == 200
        assert response.data == {"status": "ok", "detail": "DB pool metrics emitted to Prometheus."}
        emit.assert_called_once_with()

    def test_emit_rejects_get(self, emit):
        assert self._emit_call(UserFactory(is_staff=True), "get").status_code == 405

    def test_emit_failure_returns_500(self, emit):
        emit.side_effect = RuntimeError("boom")
        response = self._emit_call(UserFactory(is_staff=True))
        assert response.status_code == 500
        assert response.data["status"] == "error"
        assert response.data["detail"] == "boom"


# ---------------------------------------------------------------------------
# get_pool_config / calculate_pool_limits
# ---------------------------------------------------------------------------

class TestGetPoolConfig:
    def test_defaults(self):
        config = get_pool_config()
        assert (config["_pool_min"], config["_pool_max"]) == (2, 16)  # 4 workers * 4 conns
        assert config["_conn_max_age"] == 60
        assert config["_statement_timeout_ms"] == 30000
        assert config["connect_timeout"] == 10
        assert config["options"] == "-c statement_timeout=30000ms"
        assert config["POOL_OPTIONS"] == {
            "POOL_SIZE": 2, "MAX_OVERFLOW": 14, "RECYCLE": 300, "TIMEOUT": 10, "PRE_PING": True,
        }
        assert config["pool"] == {
            "min_size": 2, "max_size": 16, "reconnect_timeout": 10, "max_idle": 300.0,
        }

    def test_environment_overrides(self, monkeypatch):
        monkeypatch.setenv("WEB_CONCURRENCY", "2")
        monkeypatch.setenv("DB_CONNECTIONS_PER_WORKER", "5")
        monkeypatch.setenv("DB_POOL_MIN_SIZE", "3")
        monkeypatch.setenv("CONN_MAX_AGE", "120")
        monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "5000")
        monkeypatch.setenv("DB_POOL_IDLE_TIMEOUT_MS", "60000")
        config = get_pool_config()
        assert (config["_pool_min"], config["_pool_max"]) == (3, 10)
        assert config["_conn_max_age"] == 120
        assert config["options"] == "-c statement_timeout=5000ms"
        assert config["POOL_OPTIONS"]["RECYCLE"] == 60

    def test_explicit_arguments_override_environment(self, monkeypatch):
        monkeypatch.setenv("WEB_CONCURRENCY", "100")
        config = get_pool_config(workers=3, connections_per_worker=2, minimum=1, hard_limit=40)
        assert (config["_pool_min"], config["_pool_max"]) == (1, 6)
        assert config["POOL_OPTIONS"]["MAX_OVERFLOW"] == 5

    def test_hard_limit_caps_max(self):
        assert calculate_pool_limits(workers=100, connections_per_worker=10, hard_limit=20) == (2, 20)

    def test_min_never_exceeds_max(self):
        assert calculate_pool_limits(workers=1, connections_per_worker=1, minimum=5, hard_limit=3) == (3, 3)


# ---------------------------------------------------------------------------
# emit_db_pool_metrics_task
# ---------------------------------------------------------------------------

class TestEmitDbPoolMetricsTask:
    def test_delegates_to_emit_pool_metrics(self):
        with patch("soroscan.db_pool.emit_pool_metrics") as emit:
            assert emit_db_pool_metrics_task() is None
        emit.assert_called_once_with()

    def test_task_is_registered_with_celery_name(self):
        assert emit_db_pool_metrics_task.name == "soroscan.ingest.tasks.emit_db_pool_metrics_task"

    def test_sets_each_gauge_from_pg_stat_activity(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (13, 4, 7, 2, 1)
        connection = MagicMock(vendor="postgresql")
        connection.cursor.return_value.__enter__.return_value = cursor
        gauges = {}

        def fake_gauge(_cls, name, _doc):
            return gauges.setdefault(name, MagicMock())

        with patch("django.db.connection", connection), patch(
            "soroscan.ingest.metrics._get_or_create", side_effect=fake_gauge
        ):
            emit_db_pool_metrics_task()

        assert {n: g.set.call_args.args[0] for n, g in gauges.items()} == {
            "soroscan_db_connections_total": 13,
            "soroscan_db_connections_active": 4,
            "soroscan_db_connections_idle": 7,
            "soroscan_db_connections_wait_queue": 2,
            "soroscan_db_connections_idle_in_transaction": 1,
        }

    def test_noop_without_postgresql(self):
        connection = MagicMock(vendor="sqlite")
        with patch("django.db.connection", connection), patch(
            "soroscan.ingest.metrics._get_or_create"
        ) as get_gauge:
            emit_db_pool_metrics_task()
        connection.cursor.assert_not_called()
        get_gauge.assert_not_called()
