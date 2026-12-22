"""Tests for SC-13 indexer event statistics endpoints and client method (#2098)."""

from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse
from rest_framework import status
from stellar_sdk import Keypair, StrKey

from soroscan.ingest.stellar_client import SorobanClient

VALID_INDEXER = StrKey.encode_ed25519_public_key(bytes(32))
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


def _configure_simulation_settings(settings):
    settings.SOROBAN_RPC_URL = "https://soroban-testnet.stellar.org"
    settings.STELLAR_NETWORK_PASSPHRASE = "Test SDF Network ; September 2015"
    settings.SOROSCAN_CONTRACT_ID = VALID_CONTRACT_ID
    settings.INDEXER_SECRET_KEY = Keypair.random().secret


@pytest.mark.django_db
class TestIngestIndexerStatsView:
    def _url(self, address):
        return reverse("indexer-stats", kwargs={"address": address})

    def test_returns_stats_for_valid_address(self, authenticated_client):
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_indexer_stats.return_value = (True, 42)
            response = authenticated_client.get(self._url(VALID_INDEXER))

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"indexer": VALID_INDEXER, "events_recorded": 42}
        mock_client_cls.return_value.get_indexer_stats.assert_called_once_with(
            VALID_INDEXER
        )

    def test_zero_events_returns_zero_not_error(self, authenticated_client):
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_indexer_stats.return_value = (True, 0)
            response = authenticated_client.get(self._url(VALID_INDEXER))

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"indexer": VALID_INDEXER, "events_recorded": 0}

    @pytest.mark.parametrize(
        "bad_address",
        ["not-an-address", VALID_CONTRACT_ID, "G" + "A" * 10],
    )
    def test_rejects_invalid_address_with_400(self, authenticated_client, bad_address):
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            response = authenticated_client.get(self._url(bad_address))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["status"] == "error"
        assert "error" in response.data
        mock_client_cls.return_value.get_indexer_stats.assert_not_called()

    def test_failed_contract_read_returns_400(self, authenticated_client):
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_indexer_stats.return_value = (
                False,
                "No keypair configured for simulation",
            )
            response = authenticated_client.get(self._url(VALID_INDEXER))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {
            "status": "error",
            "error": "No keypair configured for simulation",
        }

    def test_unauthenticated_request_rejected(self, api_client):
        response = api_client.get(self._url(VALID_INDEXER))
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_repeated_request_uses_simulation_cache(
        self, authenticated_client, settings
    ):
        _configure_simulation_settings(settings)
        with patch.object(SorobanClient, "_run_simulation", return_value=7) as mock_sim:
            first = authenticated_client.get(self._url(VALID_INDEXER))
            second = authenticated_client.get(self._url(VALID_INDEXER))

        assert first.status_code == status.HTTP_200_OK
        assert second.status_code == status.HTTP_200_OK
        assert first.data == {"indexer": VALID_INDEXER, "events_recorded": 7}
        assert second.data == {"indexer": VALID_INDEXER, "events_recorded": 7}
        assert mock_sim.call_count == 1
        assert mock_sim.call_args[0][0] == "events_recorded_by"


@pytest.mark.django_db
class TestV1IndexerStatsView:
    def _url(self, address):
        return reverse("v1-indexer-stats", kwargs={"address": address})

    def test_returns_camel_case_stats_for_valid_address(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_indexer_stats.return_value = (True, 15)
            response = authenticated_client.get(self._url(VALID_INDEXER))

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"indexer": VALID_INDEXER, "eventsRecorded": 15}
        mock_client_cls.return_value.get_indexer_stats.assert_called_once_with(
            VALID_INDEXER
        )

    def test_zero_events_returns_zero_not_error(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_indexer_stats.return_value = (True, 0)
            response = authenticated_client.get(self._url(VALID_INDEXER))

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"indexer": VALID_INDEXER, "eventsRecorded": 0}

    @pytest.mark.parametrize(
        "bad_address",
        ["not-an-address", VALID_CONTRACT_ID, "G" + "A" * 54],
    )
    def test_rejects_invalid_address_with_400(self, authenticated_client, bad_address):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            response = authenticated_client.get(self._url(bad_address))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"
        mock_client_cls.return_value.get_indexer_stats.assert_not_called()

    def test_failed_contract_read_returns_400(self, authenticated_client):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.get_indexer_stats.return_value = (
                False,
                "No keypair configured for simulation",
            )
            response = authenticated_client.get(self._url(VALID_INDEXER))

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {
            "code": "CONTRACT_READ_FAILED",
            "message": "No keypair configured for simulation",
        }

    def test_unauthenticated_request_rejected(self, api_client):
        response = api_client.get(self._url(VALID_INDEXER))
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_repeated_request_uses_simulation_cache(
        self, authenticated_client, settings
    ):
        _configure_simulation_settings(settings)
        with patch.object(SorobanClient, "_run_simulation", return_value=9) as mock_sim:
            first = authenticated_client.get(self._url(VALID_INDEXER))
            second = authenticated_client.get(self._url(VALID_INDEXER))

        assert first.status_code == status.HTTP_200_OK
        assert second.status_code == status.HTTP_200_OK
        assert first.data == {"indexer": VALID_INDEXER, "eventsRecorded": 9}
        assert second.data == {"indexer": VALID_INDEXER, "eventsRecorded": 9}
        assert mock_sim.call_count == 1
        assert mock_sim.call_args[0][0] == "events_recorded_by"
