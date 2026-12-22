"""Tests for get_alert_action_map and the dev summary view."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from soroscan.ingest.models import RemediationRule
from soroscan.ingest.services.incident_playbooks import (
    ALERT_DB_POOL_EXHAUSTED,
    ALERT_INGESTION_LAG,
    ALERT_RPC_UNAVAILABLE,
    ALERT_WEBHOOK_FAILURE_BURST,
    default_remediation_rule_specs,
    get_alert_action_map,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
RULES_PATH = REPO_ROOT / "k8s" / "prometheus-rules.yaml"

DOCUMENTED_ALERTS = {
    ALERT_INGESTION_LAG,
    ALERT_WEBHOOK_FAILURE_BURST,
    ALERT_DB_POOL_EXHAUSTED,
    ALERT_RPC_UNAVAILABLE,
}


def _prometheus_alert_names() -> set[str]:
    document = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    return {
        rule["alert"]
        for group in document["spec"]["groups"]
        for rule in group["rules"]
        if "alert" in rule
    }


@pytest.mark.django_db
class TestGetAlertActionMap:
    def test_returns_all_documented_alerts(self):
        action_map = get_alert_action_map()
        assert set(action_map) == DOCUMENTED_ALERTS

    def test_every_alert_has_non_empty_actions_and_metadata(self):
        action_map = get_alert_action_map()
        valid_conditions = {choice[0] for choice in RemediationRule.CONDITION_CHOICES}
        prometheus_alerts = _prometheus_alert_names()

        for key, mapping in action_map.items():
            assert mapping["automated_actions"], key
            assert mapping["manual_actions"], key
            assert all(action.get("type") for action in mapping["automated_actions"]), key
            assert mapping["severity"] == "critical", key
            assert mapping["prometheus_alert"] in prometheus_alerts, key
            assert mapping["remediation_condition"] in valid_conditions, key
            assert mapping["default_condition"]["type"] == mapping["remediation_condition"], key
            assert (REPO_ROOT / mapping["playbook"]).exists(), key

    def test_seed_specs_match_map_entries(self):
        action_map = get_alert_action_map()
        specs = default_remediation_rule_specs()

        assert {spec["name"] for spec in specs} == {
            f"playbook:{key}" for key in action_map
        }
        for spec in specs:
            key = spec["name"].removeprefix("playbook:")
            mapping = action_map[key]
            assert spec["condition"] == mapping["default_condition"]
            assert spec["actions"] == mapping["automated_actions"]
            assert spec["playbook"] == mapping["playbook"]
            assert spec["prometheus_alert"] == mapping["prometheus_alert"]


@pytest.mark.django_db
class TestDevSummaryViewAccess:
    def test_anonymous_request_returns_200_and_expected_shape(self):
        client = APIClient()
        response = client.get(reverse("dev-summary"))

        assert response.status_code == 200
        data = response.json()
        assert set(data) == {"unfinished_issues", "active_contributors", "recent_prs"}
        assert isinstance(data["unfinished_issues"], dict)
        assert isinstance(data["unfinished_issues"]["count"], int)
        assert isinstance(data["unfinished_issues"]["source"], str)
        assert isinstance(data["active_contributors"], int)
        assert isinstance(data["recent_prs"], list)

    def test_staff_request_returns_200_and_expected_shape(self):
        from soroscan.ingest.tests.factories import UserFactory

        staff_user = UserFactory(is_staff=True)
        client = APIClient()
        client.force_authenticate(user=staff_user)
        response = client.get(reverse("dev-summary"))

        assert response.status_code == 200
        data = response.json()
        assert set(data) == {"unfinished_issues", "active_contributors", "recent_prs"}
        assert isinstance(data["recent_prs"], list)

    @pytest.mark.parametrize("debug", [False, True])
    def test_view_is_available_regardless_of_debug(self, debug):
        client = APIClient()
        with override_settings(DEBUG=debug):
            response = client.get(reverse("dev-summary"))
        assert response.status_code == 200
        assert "unfinished_issues" in response.json()
