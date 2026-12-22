"""
Tests for contract snapshot capture, diff tracking, API, GraphQL, admin, and tasks.
"""

import hashlib
import json
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from soroscan.ingest.models import ContractSnapshot, StateChange
from soroscan.ingest.services.contract_state import (
    DEFAULT_MAX_SNAPSHOT_BYTES,
    DEFAULT_SNAPSHOT_INTERVAL,
    compute_state_diff,
    create_contract_snapshot,
    decode_state_payload,
    get_state_at_ledger,
    max_snapshot_bytes,
    normalize_state_payload,
    should_snapshot_contract,
    snapshot_interval,
)
from soroscan.ingest.tasks import snapshot_contract_state
from soroscan.ingest.tests.factories import TrackedContractFactory, UserFactory

User = get_user_model()


@pytest.mark.django_db
class TestStateDiff:
    def test_detects_nested_update(self):
        old = {"config": {"paused": False, "limit": 10}}
        new = {"config": {"paused": True, "limit": 10}}
        changes = compute_state_diff(old, new)
        assert len(changes) == 1
        assert changes[0]["field_name"] == "config.paused"
        assert changes[0]["change_type"] == StateChange.ChangeType.UPDATE

    def test_detects_array_insert(self):
        old = {"items": ["a"]}
        new = {"items": ["a", "b"]}
        changes = compute_state_diff(old, new)
        assert any(
            c["field_name"] == "items[1]" and c["change_type"] == "insert"
            for c in changes
        )

    def test_detects_top_level_insert(self):
        changes = compute_state_diff({}, {"supply": 100})
        assert changes[0]["change_type"] == StateChange.ChangeType.INSERT
        assert changes[0]["field_name"] == "supply"


@pytest.mark.django_db
class TestSnapshotService:
    def test_create_snapshot_records_changes(self):
        contract = TrackedContractFactory(last_indexed_ledger=1000)
        create_contract_snapshot(contract, 1000, {"supply": 100})
        create_contract_snapshot(contract, 2000, {"supply": 150, "paused": True})

        snapshots = ContractSnapshot.objects.filter(contract=contract).order_by(
            "ledger_sequence"
        )
        assert snapshots.count() == 2
        latest = snapshots.last()
        field_names = {c.field_name for c in latest.changes.all()}
        assert "supply" in field_names
        assert "paused" in field_names

    def test_should_snapshot_at_interval(self):
        contract = TrackedContractFactory(last_indexed_ledger=2000)
        assert should_snapshot_contract(contract, interval=1000) is True
        contract.last_indexed_ledger = 1500
        assert should_snapshot_contract(contract, interval=1000) is False

    def test_normalize_compresses_large_payload(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = 200
        large = {"entries": {"k": "x" * 500}}
        prepared = normalize_state_payload(large)
        assert prepared.get("_compressed") or prepared.get("_truncated")
        decoded = decode_state_payload(prepared)
        if prepared.get("_compressed"):
            assert decoded["entries"]["k"].startswith("x")


@pytest.mark.django_db
class TestSnapshotAPI:
    def test_list_snapshots_with_ledger_filters(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user, last_indexed_ledger=3000)
        create_contract_snapshot(contract, 1000, {"v": 1})
        create_contract_snapshot(contract, 2000, {"v": 2})
        create_contract_snapshot(contract, 3000, {"v": 3})

        client = APIClient()
        client.force_authenticate(user=user)
        url = reverse("contract-snapshots", kwargs={"pk": contract.pk})
        response = client.get(url, {"ledger_min": 1500, "ledger_max": 2500})

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1
        assert response.data[0]["ledger_sequence"] == 2000
        assert len(response.data[0]["changes"]) >= 0

    def _url_for(self, contract):
        return reverse("contract-snapshots", kwargs={"pk": contract.pk})

    def _seeded_client_and_contract(self):
        user = UserFactory()
        contract = TrackedContractFactory(owner=user, last_indexed_ledger=3000)
        create_contract_snapshot(contract, 1000, {"v": 1})
        create_contract_snapshot(contract, 2000, {"v": 2})
        create_contract_snapshot(contract, 3000, {"v": 3})
        client = APIClient()
        client.force_authenticate(user=user)
        return client, contract

    def test_ledger_min_only_returns_snapshots_at_or_above(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_min": 2000})

        assert response.status_code == status.HTTP_200_OK
        sequences = {row["ledger_sequence"] for row in response.data}
        assert sequences == {2000, 3000}

    def test_ledger_max_only_returns_snapshots_at_or_below(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_max": 2000})

        assert response.status_code == status.HTTP_200_OK
        sequences = {row["ledger_sequence"] for row in response.data}
        assert sequences == {1000, 2000}

    def test_non_numeric_ledger_min_returns_400(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_min": "abc"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "ledger_min" in response.data

    def test_non_numeric_ledger_max_returns_400(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_max": "abc"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "ledger_max" in response.data

    def test_empty_ledger_bound_returns_400(self):
        # A whitespace-only value used to raise ValueError out of int() and
        # surface as a 500; it must be a 400 now.
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_min": "   "})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "ledger_min" in response.data

    def test_negative_ledger_bound_returns_400(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_min": -5})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "ledger_min" in response.data

    def test_ledger_min_greater_than_max_returns_400(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(
            self._url_for(contract), {"ledger_min": 2500, "ledger_max": 1500}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "ledger_min" in response.data

    def test_huge_ledger_bound_beyond_bigint_returns_400(self):
        # Larger than PostgreSQL bigint max; must be rejected with 400 rather
        # than blowing up at query time as a 500.
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract), {"ledger_min": 2**63})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "ledger_min" in response.data

    def test_omitted_bounds_return_all_snapshots(self):
        client, contract = self._seeded_client_and_contract()
        response = client.get(self._url_for(contract))

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 3


@pytest.mark.django_db
class TestSnapshotGraphQL:
    def test_contract_state_query(self):
        from soroscan.ingest.schema import schema

        contract = TrackedContractFactory(last_indexed_ledger=1000)
        create_contract_snapshot(contract, 1000, {"supply": 42})

        query = """
        query($contractId: String!, $ledger: Int!) {
          contractState(contractId: $contractId, ledger: $ledger) {
            contractId
            ledger
            stateData
          }
        }
        """
        result = schema.execute_sync(
            query,
            variable_values={
                "contractId": contract.contract_id,
                "ledger": 1000,
            },
        )
        assert result.errors is None
        assert result.data["contractState"]["ledger"] == 1000
        assert result.data["contractState"]["stateData"]["supply"] == 42


@pytest.mark.django_db
class TestSnapshotTask:
    @patch("soroscan.ingest.tasks.SorobanClient")
    def test_snapshot_task_captures_eligible_contracts(self, mock_client_cls):
        contract = TrackedContractFactory(is_active=True, last_indexed_ledger=1000)
        TrackedContractFactory(is_active=True, last_indexed_ledger=1001)

        mock_client = MagicMock()
        mock_client.get_contract_state.return_value = {"entries": {}}
        mock_client_cls.return_value = mock_client

        result = snapshot_contract_state()
        assert result["captured"] == 1
        assert ContractSnapshot.objects.filter(contract=contract).count() == 1


@pytest.mark.django_db
class TestSnapshotAdmin:
    def test_state_timeline_view(self):
        admin_user = UserFactory(is_staff=True, is_superuser=True)
        contract = TrackedContractFactory()
        create_contract_snapshot(contract, 1000, {"supply": 1})
        create_contract_snapshot(contract, 2000, {"supply": 2})

        client = Client()
        client.force_login(admin_user)
        url = reverse("admin:ingest_trackedcontract_state_timeline", args=[contract.pk])
        response = client.get(url)

        assert response.status_code == 200
        assert b"State timeline" in response.content
        assert b"1000" in response.content
        assert b"2000" in response.content


@pytest.mark.django_db
class TestGetStateAtLedger:
    """get_state_at_ledger returns the latest snapshot at or before a ledger."""

    @pytest.fixture
    def contract(self):
        contract = TrackedContractFactory(last_indexed_ledger=3000)
        create_contract_snapshot(contract, 1000, {"supply": 100, "paused": False})
        create_contract_snapshot(contract, 2000, {"supply": 150, "paused": False})
        create_contract_snapshot(contract, 3000, {"supply": 150, "paused": True})
        return contract

    def _state(self, contract, ledger):
        snapshot = get_state_at_ledger(contract, ledger)
        return snapshot, decode_state_payload(snapshot.state_data) if snapshot else None

    @pytest.mark.parametrize(
        "ledger,expected_ledger,expected_state",
        [
            (1000, 1000, {"supply": 100, "paused": False}),
            (2000, 2000, {"supply": 150, "paused": False}),
            (3000, 3000, {"supply": 150, "paused": True}),
        ],
    )
    def test_exact_snapshot_ledger(
        self, contract, ledger, expected_ledger, expected_state
    ):
        snapshot, state = self._state(contract, ledger)
        assert snapshot.ledger_sequence == expected_ledger
        assert state == expected_state

    @pytest.mark.parametrize(
        "ledger,expected_ledger", [(1001, 1000), (1999, 1000), (2500, 2000)]
    )
    def test_between_snapshots_returns_the_earlier_one(
        self, contract, ledger, expected_ledger
    ):
        snapshot, _ = self._state(contract, ledger)
        assert snapshot.ledger_sequence == expected_ledger

    def test_between_snapshots_includes_the_changes_up_to_that_point(self, contract):
        snapshot, state = self._state(contract, 2999)
        assert state == {"supply": 150, "paused": False}
        changes = {
            c.field_name: (c.old_value, c.new_value) for c in snapshot.changes.all()
        }
        assert changes == {"supply": (100, 150)}

    @pytest.mark.parametrize("ledger", [3001, 10_000_000])
    def test_after_the_last_snapshot_returns_the_latest(self, contract, ledger):
        snapshot, state = self._state(contract, ledger)
        assert snapshot.ledger_sequence == 3000
        assert state == {"supply": 150, "paused": True}

    @pytest.mark.parametrize("ledger", [999, 1, 0, -1])
    def test_before_the_first_snapshot_returns_none(self, contract, ledger):
        # No state is known before the first snapshot, so callers get None
        # (the GraphQL contractState query then returns null).
        assert get_state_at_ledger(contract, ledger) is None

    def test_contract_without_snapshots_returns_none(self):
        contract = TrackedContractFactory()
        assert get_state_at_ledger(contract, 5000) is None

    def test_ignores_other_contracts_snapshots(self, contract):
        other = TrackedContractFactory()
        create_contract_snapshot(other, 2500, {"supply": 999})
        snapshot, state = self._state(contract, 2600)
        assert snapshot.contract_id == contract.pk
        assert state == {"supply": 150, "paused": False}

    def test_snapshots_created_out_of_order(self):
        contract = TrackedContractFactory()
        create_contract_snapshot(contract, 3000, {"v": 3})
        create_contract_snapshot(contract, 1000, {"v": 1})
        assert get_state_at_ledger(contract, 2000).ledger_sequence == 1000
        assert get_state_at_ledger(contract, 5000).ledger_sequence == 3000

    def test_compressed_snapshot_is_returned_and_decodes(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = 200
        contract = TrackedContractFactory()
        state = {"entries": {"k": "x" * 500}}
        create_contract_snapshot(contract, 1000, state)
        snapshot = get_state_at_ledger(contract, 1500)
        assert snapshot.state_data["_compressed"] is True
        assert decode_state_payload(snapshot.state_data) == state


class TestSnapshotSettings:
    def test_snapshot_interval_uses_setting(self, settings):
        settings.CONTRACT_SNAPSHOT_INTERVAL = 250
        assert snapshot_interval() == 250

    def test_snapshot_interval_coerces_strings(self, settings):
        settings.CONTRACT_SNAPSHOT_INTERVAL = "500"
        assert snapshot_interval() == 500

    def test_snapshot_interval_falls_back_to_default(self, settings):
        del settings.CONTRACT_SNAPSHOT_INTERVAL
        assert snapshot_interval() == DEFAULT_SNAPSHOT_INTERVAL == 1000

    def test_max_snapshot_bytes_uses_setting(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = 4096
        assert max_snapshot_bytes() == 4096

    def test_max_snapshot_bytes_coerces_strings(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = "2048"
        assert max_snapshot_bytes() == 2048

    def test_max_snapshot_bytes_falls_back_to_default(self, settings):
        del settings.CONTRACT_SNAPSHOT_MAX_BYTES
        assert max_snapshot_bytes() == DEFAULT_MAX_SNAPSHOT_BYTES == 1_048_576

    @pytest.mark.django_db
    def test_interval_setting_drives_should_snapshot(self, settings):
        settings.CONTRACT_SNAPSHOT_INTERVAL = 250
        contract = TrackedContractFactory(last_indexed_ledger=750)
        assert should_snapshot_contract(contract) is True
        contract.last_indexed_ledger = 1100
        assert should_snapshot_contract(contract) is False


def _incompressible(seed: str, length: int) -> str:
    """Deterministic high-entropy text, so gzip cannot shrink it under the limit."""
    out, block = [], seed.encode()
    while sum(map(len, out)) < length:
        block = hashlib.sha256(block).digest()
        out.append(block.hex())
    return "".join(out)[:length]


class TestSnapshotSizeLimit:
    def test_small_state_is_stored_unchanged(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = 1024
        state = {"supply": 1}
        assert normalize_state_payload(state) is state

    def test_state_exactly_at_the_limit_is_not_altered(self, settings):
        state = {"k": "v" * 10}
        size = len(json.dumps(state, separators=(",", ":"), sort_keys=True))
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = size
        assert normalize_state_payload(state) == state

    def test_oversized_incompressible_state_is_truncated(self, settings):
        limit = 400
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = limit
        state = {f"key{i}": _incompressible(f"s{i}", 60) for i in range(10)}
        original_size = len(json.dumps(state, separators=(",", ":"), sort_keys=True))

        stored = normalize_state_payload(state)

        assert stored["_truncated"] is True
        assert stored["_original_size"] == original_size
        kept = [k for k in state if k in stored]
        dropped = stored["_truncated_keys"]
        # Keys are kept in order until the budget (half the limit) is spent;
        # every other key is listed, so nothing is silently lost.
        assert kept and dropped
        assert sorted(kept + dropped) == sorted(state)
        assert all(stored[k] == state[k] for k in kept)
        kept_size = 2 + sum(
            len(json.dumps({k: state[k]}, separators=(",", ":"))) for k in kept
        )
        assert kept_size <= limit // 2

    def test_truncated_state_decodes_without_markers(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = 400
        state = {f"key{i}": _incompressible(f"d{i}", 60) for i in range(10)}
        decoded = decode_state_payload(normalize_state_payload(state))
        assert "_truncated" not in decoded
        assert "_original_size" not in decoded
        assert "_truncated_keys" in decoded

    @pytest.mark.django_db
    def test_truncated_snapshot_round_trips_through_get_state_at_ledger(self, settings):
        settings.CONTRACT_SNAPSHOT_MAX_BYTES = 400
        contract = TrackedContractFactory()
        state = {f"key{i}": _incompressible(f"g{i}", 60) for i in range(10)}
        create_contract_snapshot(contract, 1000, state)
        snapshot = get_state_at_ledger(contract, 1000)
        assert snapshot.state_data["_truncated"] is True
        assert set(decode_state_payload(snapshot.state_data)["_truncated_keys"]) <= set(
            state
        )
