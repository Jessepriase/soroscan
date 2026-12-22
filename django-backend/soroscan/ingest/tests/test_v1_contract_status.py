"""Tests for GET /v1/contract-status (SC-28, #2085)."""

from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse
from rest_framework import status
from stellar_sdk import Keypair, StrKey

from soroscan.ingest.stellar_client import SorobanClient

VALID_ADMIN = StrKey.encode_ed25519_public_key(bytes(32))
VALID_CONTRACT_ID = StrKey.encode_contract(bytes(32))


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def setup_throttle_rates(settings):
    if "DEFAULT_THROTTLE_RATES" not in settings.REST_FRAMEWORK:
        settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = {}
    settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"].update(
        {
            "anon": "1000/hour",
            "user": "10000/hour",
            "ingest": "100/hour",
        }
    )


@pytest.mark.django_db
class TestV1ContractStatusView:
    def _url(self):
        return reverse("v1-contract-status")

    def test_returns_active_contract_status(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_contract_status.return_value = (
                True,
                {"paused": False, "admin": VALID_ADMIN, "total_events": 42},
            )
            response = authenticated_client.get(self._url())

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {
            "paused": False,
            "admin": VALID_ADMIN,
            "totalEvents": 42,
        }

    def test_returns_paused_contract_status(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_contract_status.return_value = (
                True,
                {"paused": True, "admin": VALID_ADMIN, "total_events": 42},
            )
            response = authenticated_client.get(self._url())

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {
            "paused": True,
            "admin": VALID_ADMIN,
            "totalEvents": 42,
        }

    def test_returns_null_admin_when_uninitialized(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_contract_status.return_value = (
                True,
                {"paused": False, "admin": None, "total_events": 0},
            )
            response = authenticated_client.get(self._url())

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {
            "paused": False,
            "admin": None,
            "totalEvents": 0,
        }

    def test_failed_contract_read_returns_400(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_contract_status.return_value = (
                False,
                "No keypair configured for simulation",
            )
            response = authenticated_client.get(self._url())

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {
            "code": "CONTRACT_READ_FAILED",
            "message": "No keypair configured for simulation",
        }

    def test_unauthenticated_request_rejected(self, api_client):
        response = api_client.get(self._url())
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_repeated_request_uses_simulation_cache(
        self, authenticated_client, settings
    ):
        settings.SOROBAN_RPC_URL = "https://soroban-testnet.stellar.org"
        settings.STELLAR_NETWORK_PASSPHRASE = "Test SDF Network ; September 2015"
        settings.SOROSCAN_CONTRACT_ID = VALID_CONTRACT_ID
        settings.INDEXER_SECRET_KEY = Keypair.random().secret

        with patch.object(
            SorobanClient,
            "_run_simulation",
            side_effect=[False, VALID_ADMIN, 42],
        ) as mock_sim:
            first = authenticated_client.get(self._url())
            second = authenticated_client.get(self._url())

        assert first.status_code == status.HTTP_200_OK
        assert second.status_code == status.HTTP_200_OK
        expected = {"paused": False, "admin": VALID_ADMIN, "totalEvents": 42}
        assert first.data == expected
        assert second.data == expected
        assert mock_sim.call_count == 3
        assert [call.args[0] for call in mock_sim.call_args_list] == [
            "is_paused",
            "get_admin",
            "total_events",
        ]
