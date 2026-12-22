"""Tests for SC-29 batch event recording serializer, client, and API endpoints (#2097)."""

from unittest.mock import patch

import pytest
from django.urls import reverse
from rest_framework import status
from stellar_sdk import Keypair, StrKey, scval
from stellar_sdk.xdr import SCAddressType, SCValType

from soroscan.ingest.serializers import RecordEventsBatchRequestSerializer
from soroscan.ingest.stellar_client import (
    SorobanClient,
    TransactionResult,
    decode_total_events_from_result_xdr,
)

VALID_CONTRACT_ID = StrKey.encode_contract(bytes(32))
HEX_CONTRACT_ID = "C" + "ab" * 32


def _make_entry(event_type="transfer", payload_hash="a" * 64, contract_id=VALID_CONTRACT_ID):
    return {
        "contract_id": contract_id,
        "event_type": event_type,
        "payload_hash": payload_hash,
    }


def _make_v1_entry(event_type="transfer", payload_hash="a" * 64, contract_id=VALID_CONTRACT_ID):
    return {
        "contractId": contract_id,
        "eventType": event_type,
        "payloadHash": payload_hash,
    }


@pytest.fixture(autouse=True)
def clear_cache():
    from django.core.cache import cache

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
            "graphql": "500/hour",
        }
    )


class TestRecordEventsBatchSerializer:
    def test_accepts_1_to_25_entries(self):
        single = RecordEventsBatchRequestSerializer(data={"events": [_make_entry()]})
        assert single.is_valid(), single.errors

        full = RecordEventsBatchRequestSerializer(
            data={"events": [_make_entry(event_type=f"ev_{i}") for i in range(25)]}
        )
        assert full.is_valid(), full.errors

    def test_rejects_empty_batch(self):
        serializer = RecordEventsBatchRequestSerializer(data={"events": []})
        assert not serializer.is_valid()
        assert "events" in serializer.errors

    def test_rejects_more_than_25_entries(self):
        serializer = RecordEventsBatchRequestSerializer(
            data={"events": [_make_entry() for _ in range(26)]}
        )
        assert not serializer.is_valid()
        assert "events" in serializer.errors

    @pytest.mark.parametrize(
        "bad_entry",
        [
            {"contract_id": "invalid", "event_type": "swap", "payload_hash": "a" * 64},
            {"contract_id": VALID_CONTRACT_ID, "event_type": "x" * 101, "payload_hash": "a" * 64},
            {"contract_id": VALID_CONTRACT_ID, "event_type": "swap", "payload_hash": "z" * 64},
            {"contract_id": VALID_CONTRACT_ID, "event_type": "swap", "payload_hash": "a" * 63},
        ],
    )
    def test_rejects_malformed_entry(self, bad_entry):
        serializer = RecordEventsBatchRequestSerializer(data={"events": [bad_entry]})
        assert not serializer.is_valid()
        assert "events" in serializer.errors


class TestSorobanClientRecordEventsBatch:
    def test_encodes_event_entry_vec_with_sorted_struct_keys(self):
        keypair = Keypair.random()
        client = SorobanClient(
            rpc_url="https://soroban-testnet.stellar.org",
            network_passphrase="Test SDF Network ; September 2015",
            contract_id=VALID_CONTRACT_ID,
            secret_key=keypair.secret,
        )
        expected = TransactionResult(
            success=True,
            tx_hash="txbatch001",
            status="PENDING",
        )
        entries = [
            {
                "contract_id": VALID_CONTRACT_ID,
                "event_type": "transfer",
                "payload_hash": "11" * 32,
            },
            {
                "contract_id": HEX_CONTRACT_ID,
                "event_type": "swap",
                "payload_hash": "22" * 32,
            },
        ]
        expected_hashes = [
            StrKey.decode_contract(VALID_CONTRACT_ID).hex(),
            HEX_CONTRACT_ID[1:].lower(),
        ]

        with patch.object(
            client, "_submit_contract_transaction", return_value=expected
        ) as mock_submit:
            result = client.record_events_batch(entries)

        assert result == expected
        mock_submit.assert_called_once()
        kwargs = mock_submit.call_args.kwargs
        assert kwargs["function_name"] == "record_events_batch"
        assert kwargs["signer"] == keypair

        params = kwargs["parameters"]
        assert len(params) == 2
        assert params[0].type == SCValType.SCV_ADDRESS
        assert params[0].address.type == SCAddressType.SC_ADDRESS_TYPE_ACCOUNT

        events_vec = params[1]
        assert events_vec.type == SCValType.SCV_VEC
        items = events_vec.vec.sc_vec
        assert len(items) == 2

        for sc_entry, source, expected_hash in zip(items, entries, expected_hashes):
            assert sc_entry.type == SCValType.SCV_MAP
            map_entries = sc_entry.map.sc_map
            keys = [entry.key.sym.sc_symbol.decode("utf-8") for entry in map_entries]
            assert all(entry.key.type == SCValType.SCV_SYMBOL for entry in map_entries)
            # Soroban struct fields must be encoded alphabetically.
            assert keys == ["contract_id", "event_type", "payload_hash"]

            contract_val, event_type_val, hash_val = [entry.val for entry in map_entries]
            assert contract_val.type == SCValType.SCV_ADDRESS
            assert contract_val.address.type == SCAddressType.SC_ADDRESS_TYPE_CONTRACT
            contract_ref = contract_val.address.contract_id
            if not hasattr(contract_ref, "hash"):
                contract_ref = contract_ref.contract_id
            assert bytes(contract_ref.hash).hex() == expected_hash

            assert event_type_val.type == SCValType.SCV_SYMBOL
            assert event_type_val.sym.sc_symbol.decode("utf-8") == source["event_type"]

            assert hash_val.type == SCValType.SCV_BYTES
            assert bytes(hash_val.bytes.sc_bytes).hex() == source["payload_hash"]

    def test_no_keypair_returns_error_result(self):
        client = SorobanClient(
            rpc_url="https://soroban-testnet.stellar.org",
            network_passphrase="Test SDF Network ; September 2015",
            contract_id=VALID_CONTRACT_ID,
            secret_key=None,
        )
        result = client.record_events_batch([_make_entry()])
        assert result.success is False
        assert result.status == "error"
        assert result.error == "No keypair configured"

    def test_invalid_batch_size_returns_error_result(self):
        client = SorobanClient(
            rpc_url="https://soroban-testnet.stellar.org",
            network_passphrase="Test SDF Network ; September 2015",
            contract_id=VALID_CONTRACT_ID,
            secret_key=Keypair.random().secret,
        )
        assert client.record_events_batch([]).success is False
        too_many = [_make_entry() for _ in range(26)]
        assert client.record_events_batch(too_many).success is False

    def test_decode_total_events_from_result_xdr(self):
        encoded = scval.to_uint64(42).to_xdr()
        assert decode_total_events_from_result_xdr(encoded) == 42
        assert decode_total_events_from_result_xdr(scval.to_int64(-1).to_xdr()) is None
        assert decode_total_events_from_result_xdr(scval.to_bool(True).to_xdr()) is None
        assert decode_total_events_from_result_xdr("not-xdr") is None
        assert decode_total_events_from_result_xdr(None) is None


@pytest.mark.django_db
class TestIngestRecordEventsBatchView:
    def _url(self):
        return reverse("record-events-batch")

    def test_success_returns_202_with_decoded_total_events(self, authenticated_client):
        tx_result = TransactionResult(
            success=True,
            tx_hash="txbatch123",
            status="PENDING",
            result_xdr=scval.to_uint64(12).to_xdr(),
        )
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.record_events_batch.return_value = tx_result
            response = authenticated_client.post(
                self._url(),
                {"events": [_make_entry(), _make_entry(event_type="swap", payload_hash="b" * 64)]},
                format="json",
            )

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert response.data == {
            "status": "submitted",
            "tx_hash": "txbatch123",
            "transaction_status": "PENDING",
            "total_events": 12,
        }

    def test_success_returns_null_total_events_when_absent(self, authenticated_client):
        tx_result = TransactionResult(
            success=True,
            tx_hash="txbatch456",
            status="PENDING",
            result_xdr=None,
        )
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.record_events_batch.return_value = tx_result
            response = authenticated_client.post(
                self._url(), {"events": [_make_entry()]}, format="json"
            )

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert response.data["total_events"] is None

    def test_failed_transaction_returns_400(self, authenticated_client):
        tx_result = TransactionResult(
            success=False,
            tx_hash="",
            status="simulation_failed",
            error="ContractPaused",
        )
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.record_events_batch.return_value = tx_result
            response = authenticated_client.post(
                self._url(), {"events": [_make_entry()]}, format="json"
            )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {
            "status": "failed",
            "error": "ContractPaused",
            "transaction_status": "simulation_failed",
            "total_events": None,
        }

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"events": []},
            {"events": [_make_entry() for _ in range(26)]},
            {"events": [{"contract_id": "bad", "event_type": "swap", "payload_hash": "a" * 64}]},
        ],
    )
    def test_invalid_payload_returns_400(self, authenticated_client, payload):
        with patch("soroscan.ingest.views.SorobanClient") as mock_client_cls:
            response = authenticated_client.post(self._url(), payload, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        mock_client_cls.return_value.record_events_batch.assert_not_called()

    def test_unauthenticated_request_rejected(self, api_client):
        response = api_client.post(self._url(), {"events": [_make_entry()]}, format="json")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
class TestV1RecordEventsBatchView:
    def _url(self):
        return reverse("v1-record-events-batch")

    def test_success_returns_202_camel_case(self, authenticated_client):
        tx_result = TransactionResult(
            success=True,
            tx_hash="txv1batch",
            status="PENDING",
            result_xdr=scval.to_uint64(25).to_xdr(),
        )
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.record_events_batch.return_value = tx_result
            response = authenticated_client.post(
                self._url(),
                {"events": [_make_v1_entry()]},
                format="json",
            )

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert response.data == {
            "status": "submitted",
            "totalEvents": 25,
            "txHash": "txv1batch",
            "transactionStatus": "PENDING",
            "error": None,
        }

    def test_failed_transaction_returns_400_camel_case(self, authenticated_client):
        tx_result = TransactionResult(
            success=False,
            tx_hash="",
            status="simulation_failed",
            error="InvalidBatchSize",
        )
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            mock_client_cls.return_value.record_events_batch.return_value = tx_result
            response = authenticated_client.post(
                self._url(),
                {"events": [_make_v1_entry()]},
                format="json",
            )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {
            "status": "failed",
            "totalEvents": None,
            "txHash": "",
            "transactionStatus": "simulation_failed",
            "error": "InvalidBatchSize",
        }

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"events": "not-a-list"},
            {"events": []},
            {"events": ["not-an-object"]},
            {"events": [_make_v1_entry() for _ in range(26)]},
            {"events": [_make_v1_entry(contract_id="bad")]},
            {"events": [_make_v1_entry(event_type="x" * 101)]},
            {"events": [_make_v1_entry(payload_hash="z" * 64)]},
        ],
    )
    def test_invalid_payload_returns_400(self, authenticated_client, payload):
        with patch("soroscan.v1.views.SorobanClient") as mock_client_cls:
            response = authenticated_client.post(self._url(), payload, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"
        mock_client_cls.return_value.record_events_batch.assert_not_called()

    def test_unauthenticated_request_rejected(self, api_client):
        response = api_client.post(
            self._url(), {"events": [_make_v1_entry()]}, format="json"
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
