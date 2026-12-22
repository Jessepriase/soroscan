"""Partial tests for the uptime payload (issue #2144).

This file is the first (~10%) slice of the issue. Readiness/worker-health
paths and the remaining ``format_uptime`` boundaries are already covered or
left as follow-up (see the PR description for the full breakdown).
"""
import time

from soroscan.health import format_uptime, get_uptime_payload


class TestGetUptimePayload:
    def test_payload_reflects_patched_process_start_time(self, monkeypatch):
        monkeypatch.setattr(
            "soroscan.health.PROCESS_START_TIME", time.monotonic() - 125
        )

        payload = get_uptime_payload()

        assert payload["uptime_seconds"] >= 125
        # Human-readable field is derived from the same seconds value.
        assert payload["uptime"] == format_uptime(payload["uptime_seconds"])
        # 125 s is two minutes and change.
        assert payload["uptime"].startswith("0D:00:02:")
