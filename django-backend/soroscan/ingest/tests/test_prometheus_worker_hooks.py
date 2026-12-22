"""Tests for the Prometheus Celery worker hooks and operational collector registration."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from soroscan import celery as celery_module
from soroscan.operational_metrics import OperationalHealthCollector, register_operational_collector


@pytest.fixture
def multiproc_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    monkeypatch.setattr(celery_module, "_metrics_http_server", None)
    return tmp_path


class TestStartPrometheusMetricsServer:
    def test_starts_server_once_on_configured_port(self, multiproc_dir, monkeypatch):
        monkeypatch.setenv("PROMETHEUS_METRICS_PORT", "9123")
        fake_server = MagicMock()
        fake_thread = MagicMock()

        with (
            patch("prometheus_client.start_http_server", return_value=(fake_server, fake_thread)) as start,
            patch("prometheus_client.multiprocess.MultiProcessCollector") as collector,
        ):
            celery_module.start_prometheus_metrics_server()
            assert celery_module._metrics_http_server is fake_server
            start.assert_called_once_with(
                9123, addr="0.0.0.0", registry=collector.call_args.args[0]
            )
            collector.assert_called_once()

            celery_module.start_prometheus_metrics_server()

        assert start.call_count == 1
        assert collector.call_count == 1

    def test_defaults_to_port_9100(self, multiproc_dir, monkeypatch):
        monkeypatch.delenv("PROMETHEUS_METRICS_PORT", raising=False)
        fake_server = MagicMock()

        with (
            patch("prometheus_client.start_http_server", return_value=(fake_server, MagicMock())) as start,
            patch("prometheus_client.multiprocess.MultiProcessCollector"),
        ):
            celery_module.start_prometheus_metrics_server()

        assert start.call_args.args == (9100,)

    def test_does_not_start_without_multiproc_dir(self, monkeypatch):
        monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)
        monkeypatch.setattr(celery_module, "_metrics_http_server", None)

        with patch("prometheus_client.start_http_server") as start:
            celery_module.start_prometheus_metrics_server()

        start.assert_not_called()
        assert celery_module._metrics_http_server is None


class TestMarkPrometheusWorkerProcessDead:
    def test_marks_process_dead_when_multiproc_dir_configured(self, multiproc_dir):
        with patch("prometheus_client.multiprocess.mark_process_dead") as mark_dead:
            celery_module.mark_prometheus_worker_process_dead(pid=4242)

        mark_dead.assert_called_once_with(4242)

    def test_skips_when_pid_is_none(self, multiproc_dir):
        with patch("prometheus_client.multiprocess.mark_process_dead") as mark_dead:
            celery_module.mark_prometheus_worker_process_dead(pid=None)

        mark_dead.assert_not_called()

    def test_skips_without_multiproc_dir(self, monkeypatch):
        monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)

        with patch("prometheus_client.multiprocess.mark_process_dead") as mark_dead:
            celery_module.mark_prometheus_worker_process_dead(pid=4242)

        mark_dead.assert_not_called()


class TestChaosProbe:
    def test_returns_ok(self):
        assert celery_module.chaos_probe() == "ok"
        assert celery_module.chaos_probe.name == "soroscan.celery.chaos_probe"


class TestRegisterOperationalCollector:
    def test_registers_exactly_once(self):
        registry = MagicMock()
        registry._soroscan_operational_collector = False
        with patch("soroscan.operational_metrics.REGISTRY", registry):
            register_operational_collector()
            register_operational_collector()

        registry.register.assert_called_once()
        assert isinstance(registry.register.call_args.args[0], OperationalHealthCollector)
        assert registry._soroscan_operational_collector is True
