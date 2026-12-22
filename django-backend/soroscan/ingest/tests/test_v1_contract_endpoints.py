"""Tests for the v1 events/contracts endpoints added for the TypeScript SDK.

Covers (issues #2080-#2083):

* ``GET  /v1/contracts/{id}/events``   - shared cursor pagination, 404, 400
* ``POST /v1/events/by-contracts``     - validation bounds, filters, pagination
* ``GET  /v1/contracts/{id}/health``   - camelCase ``ContractHealth`` shape, 404
* ``GET  /v1/events``                  - behaviour unchanged by the shared helpers
"""
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from soroscan.ingest.models import ContractHealthCheck
from soroscan.ingest.tests.factories import ContractEventFactory, TrackedContractFactory

UNKNOWN_CONTRACT = "C" + "A" * 55


@pytest.fixture
def api_client():
    return APIClient()


def make_events(contract, count, event_type="swap", start_ledger=100):
    """Create ``count`` events on ``contract`` with ascending ledgers."""
    return [
        ContractEventFactory(
            contract=contract,
            event_type=event_type,
            ledger=start_ledger + offset,
            event_index=0,
        )
        for offset in range(count)
    ]


def contract_events_url(contract_id):
    return reverse("v1-contract-events", kwargs={"contract_id": contract_id})


def health_url(contract_id):
    return reverse("v1-contract-health", kwargs={"contract_id": contract_id})


@pytest.mark.django_db
class TestListEventsUnchanged:
    """#2080 / shared helper refactor: list_events behaves as before."""

    url = reverse("v1-events")

    def test_non_integer_first_is_rejected_once(self, api_client):
        response = api_client.get(self.url, {"first": "abc"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {
            "code": "INVALID_ARGUMENT",
            "message": "first must be a valid integer.",
        }

    def test_out_of_range_first_is_clamped_not_defaulted(self, api_client):
        contract = TrackedContractFactory()
        make_events(contract, 3)

        assert len(api_client.get(self.url, {"first": 9999}).data["items"]) == 3
        assert api_client.get(self.url, {"first": 0}).data["items"] == []
        assert api_client.get(self.url, {"first": -5}).data["items"] == []

    def test_malformed_cursor_keeps_legacy_error_body(self, api_client):
        response = api_client.get(self.url, {"before": "1-x"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {"error": "Invalid before cursor"}


@pytest.mark.django_db
class TestListContractEvents:
    def test_returns_only_that_contracts_events_newest_first(self, api_client):
        contract = TrackedContractFactory()
        other = TrackedContractFactory()
        make_events(contract, 3)
        make_events(other, 2, start_ledger=500)

        response = api_client.get(contract_events_url(contract.contract_id))

        assert response.status_code == status.HTTP_200_OK
        assert set(response.data) == {"items", "pageInfo", "totalCount"}
        assert response.data["totalCount"] == 3
        assert [item["ledger"] for item in response.data["items"]] == [102, 101, 100]
        assert {item["contractId"] for item in response.data["items"]} == {
            contract.contract_id
        }

    def test_event_type_filter(self, api_client):
        contract = TrackedContractFactory()
        make_events(contract, 2, event_type="swap")
        make_events(contract, 3, event_type="mint", start_ledger=200)

        response = api_client.get(
            contract_events_url(contract.contract_id), {"eventType": "mint"}
        )

        assert response.data["totalCount"] == 3
        assert {item["type"] for item in response.data["items"]} == {"mint"}

    def test_first_after_and_before_cursors(self, api_client):
        contract = TrackedContractFactory()
        make_events(contract, 5)  # ledgers 100..104, newest first: 104..100
        url = contract_events_url(contract.contract_id)

        page1 = api_client.get(url, {"first": 2}).data
        assert [i["ledger"] for i in page1["items"]] == [104, 103]
        assert page1["pageInfo"]["hasNextPage"] is True
        assert page1["pageInfo"]["hasPreviousPage"] is False

        page2 = api_client.get(
            url, {"first": 2, "after": page1["pageInfo"]["endCursor"]}
        ).data
        assert [i["ledger"] for i in page2["items"]] == [102, 101]
        assert page2["pageInfo"]["hasPreviousPage"] is True

        back = api_client.get(
            url, {"first": 2, "before": page2["pageInfo"]["startCursor"]}
        ).data
        assert [i["ledger"] for i in back["items"]] == [104, 103]

    def test_unknown_contract_returns_404_not_found(self, api_client):
        response = api_client.get(contract_events_url(UNKNOWN_CONTRACT))

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.data["code"] == "NOT_FOUND"

    def test_invalid_first_returns_400(self, api_client):
        contract = TrackedContractFactory()

        response = api_client.get(
            contract_events_url(contract.contract_id), {"first": "many"}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"

    @pytest.mark.parametrize("cursor", ["invalid", "1-", "-1-2", "a-b", "5"])
    @pytest.mark.parametrize("name", ["after", "before"])
    def test_invalid_cursor_returns_400(self, api_client, name, cursor):
        contract = TrackedContractFactory()

        response = api_client.get(
            contract_events_url(contract.contract_id), {name: cursor}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {"error": f"Invalid {name} cursor"}

    def test_contract_without_events_returns_empty_page(self, api_client):
        contract = TrackedContractFactory()

        response = api_client.get(contract_events_url(contract.contract_id))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["items"] == []
        assert response.data["totalCount"] == 0
        assert response.data["pageInfo"] == {
            "hasNextPage": False,
            "hasPreviousPage": False,
            "startCursor": None,
            "endCursor": None,
        }


@pytest.mark.django_db
class TestEventsByContracts:
    url = reverse("v1-events-by-contracts")

    def post(self, api_client, body):
        return api_client.post(self.url, body, format="json")

    def test_returns_events_for_all_requested_contracts_only(self, api_client):
        a, b, c = TrackedContractFactory.create_batch(3)
        make_events(a, 2, start_ledger=100)
        make_events(b, 2, start_ledger=200)
        make_events(c, 2, start_ledger=300)

        response = self.post(
            api_client, {"contractIds": [a.contract_id, b.contract_id]}
        )

        assert response.status_code == status.HTTP_200_OK
        assert set(response.data) == {"items", "pageInfo", "totalCount"}
        assert response.data["totalCount"] == 4
        assert {i["contractId"] for i in response.data["items"]} == {
            a.contract_id,
            b.contract_id,
        }
        assert [i["ledger"] for i in response.data["items"]] == [201, 200, 101, 100]

    def test_unknown_contract_ids_contribute_nothing(self, api_client):
        a = TrackedContractFactory()
        make_events(a, 1)

        response = self.post(
            api_client, {"contractIds": [a.contract_id, UNKNOWN_CONTRACT]}
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.data["totalCount"] == 1

    def test_filters_event_type_and_ledger_range(self, api_client):
        a = TrackedContractFactory()
        make_events(a, 3, event_type="swap", start_ledger=100)  # 100-102
        make_events(a, 3, event_type="mint", start_ledger=110)  # 110-112

        by_type = self.post(
            api_client, {"contractIds": [a.contract_id], "eventType": "mint"}
        )
        assert by_type.data["totalCount"] == 3

        ranged = self.post(
            api_client,
            {"contractIds": [a.contract_id], "startLedger": 101, "endLedger": 110},
        )
        assert sorted(i["ledger"] for i in ranged.data["items"]) == [101, 102, 110]

    def test_cursor_pagination_in_body(self, api_client):
        a = TrackedContractFactory()
        make_events(a, 5)
        body = {"contractIds": [a.contract_id], "first": 2}

        page1 = self.post(api_client, body).data
        assert [i["ledger"] for i in page1["items"]] == [104, 103]
        assert page1["pageInfo"]["hasNextPage"] is True

        page2 = self.post(
            api_client, {**body, "after": page1["pageInfo"]["endCursor"]}
        ).data
        assert [i["ledger"] for i in page2["items"]] == [102, 101]

    def test_page_size_is_an_alias_for_first(self, api_client):
        a = TrackedContractFactory()
        make_events(a, 5)

        response = self.post(api_client, {"contractIds": [a.contract_id], "pageSize": 2})

        assert len(response.data["items"]) == 2

    def test_accepts_the_maximum_number_of_contracts(self, api_client):
        contracts = TrackedContractFactory.create_batch(10)

        response = self.post(
            api_client, {"contractIds": [c.contract_id for c in contracts]}
        )

        assert response.status_code == status.HTTP_200_OK

    def test_duplicate_contract_ids_count_once(self, api_client):
        contracts = TrackedContractFactory.create_batch(10)
        ids = [c.contract_id for c in contracts]

        response = self.post(api_client, {"contractIds": ids + ids[:3]})

        assert response.status_code == status.HTTP_200_OK

    def test_empty_contract_ids_returns_400(self, api_client):
        response = self.post(api_client, {"contractIds": []})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"
        assert "at least one" in response.data["message"]

    def test_too_many_contract_ids_returns_400(self, api_client):
        ids = [f"C{n:055d}" for n in range(11)]

        response = self.post(api_client, {"contractIds": ids})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"
        assert "at most 10" in response.data["message"]

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"contractIds": None},
            {"contractIds": "CABC"},
            {"contractIds": [1, 2]},
            {"contractIds": [""]},
            {"contractIds": ["  "]},
        ],
    )
    def test_malformed_contract_ids_return_400(self, api_client, body):
        response = self.post(api_client, body)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"

    @pytest.mark.parametrize(
        "extra",
        [
            {"first": "abc"},
            {"first": True},
            {"first": 1.5},
            {"pageSize": "x"},
            {"startLedger": "x"},
            {"startLedger": -1},
            {"endLedger": -1},
            {"startLedger": 10, "endLedger": 5},
            {"eventType": 5},
            {"page": 2},
            {"after": "invalid"},
            {"before": 7},
        ],
    )
    def test_invalid_optional_params_return_400(self, api_client, extra):
        a = TrackedContractFactory()

        response = self.post(api_client, {"contractIds": [a.contract_id], **extra})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_page_one_is_accepted(self, api_client):
        a = TrackedContractFactory()

        response = self.post(api_client, {"contractIds": [a.contract_id], "page": 1})

        assert response.status_code == status.HTTP_200_OK

    def test_non_object_body_returns_400(self, api_client):
        response = self.post(api_client, [1, 2, 3])

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["code"] == "INVALID_ARGUMENT"

    def test_get_is_not_allowed(self, api_client):
        assert api_client.get(self.url).status_code == status.HTTP_405_METHOD_NOT_ALLOWED


@pytest.mark.django_db
class TestContractHealth:
    def test_healthy_contract_without_check_record(self, api_client):
        last_event = timezone.now() - timedelta(minutes=5)
        contract = TrackedContractFactory(last_event_at=last_event)

        response = api_client.get(health_url(contract.contract_id))

        assert response.status_code == status.HTTP_200_OK
        assert response.data == {
            "contractId": contract.contract_id,
            "status": "healthy",
            "lastEventTime": response.data["lastEventTime"],
            "minutesSinceLastEvent": response.data["minutesSinceLastEvent"],
            "abiDecodeErrors1h": 0,
            "consecutiveFailures": 0,
            "errorMessage": "",
            "checkedAt": None,
        }
        assert response.data["lastEventTime"].endswith("Z")
        assert response.data["minutesSinceLastEvent"] in (4, 5)

    def test_contract_that_never_emitted_is_healthy_with_null_times(self, api_client):
        contract = TrackedContractFactory(last_event_at=None)

        response = api_client.get(health_url(contract.contract_id))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["status"] == "healthy"
        assert response.data["lastEventTime"] is None
        assert response.data["minutesSinceLastEvent"] is None

    def test_healthy_check_record(self, api_client):
        contract = TrackedContractFactory()
        ContractHealthCheck.objects.create(
            contract=contract,
            status=ContractHealthCheck.Status.HEALTHY,
            last_event_time=timezone.now(),
            minutes_since_last_event=1,
        )

        response = api_client.get(health_url(contract.contract_id))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["status"] == "healthy"
        assert response.data["minutesSinceLastEvent"] == 1
        assert response.data["checkedAt"].endswith("Z")

    @pytest.mark.parametrize(
        "internal_status",
        [ContractHealthCheck.Status.DEGRADED, ContractHealthCheck.Status.FAILED],
    )
    def test_unhealthy_contract_maps_to_camel_case_shape(
        self, api_client, internal_status
    ):
        contract = TrackedContractFactory()
        last_event = timezone.now() - timedelta(hours=3)
        ContractHealthCheck.objects.create(
            contract=contract,
            status=internal_status,
            last_event_time=last_event,
            minutes_since_last_event=180,
            abi_decode_errors_1h=7,
            consecutive_failures=4,
            error_message="No events for 180 minutes",
        )

        response = api_client.get(health_url(contract.contract_id))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["contractId"] == contract.contract_id
        assert response.data["status"] == "unhealthy"
        assert response.data["minutesSinceLastEvent"] == 180
        assert response.data["abiDecodeErrors1h"] == 7
        assert response.data["consecutiveFailures"] == 4
        assert response.data["errorMessage"] == "No events for 180 minutes"
        assert response.data["lastEventTime"].endswith("Z")
        assert set(response.data) == {
            "contractId",
            "status",
            "lastEventTime",
            "minutesSinceLastEvent",
            "abiDecodeErrors1h",
            "consecutiveFailures",
            "errorMessage",
            "checkedAt",
        }

    def test_unknown_contract_returns_404_not_found(self, api_client):
        response = api_client.get(health_url(UNKNOWN_CONTRACT))

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.data == {"code": "NOT_FOUND", "message": "Contract not found"}

    def test_ingest_health_endpoint_still_reports_same_data(self, api_client):
        contract = TrackedContractFactory()
        ContractHealthCheck.objects.create(
            contract=contract,
            status=ContractHealthCheck.Status.DEGRADED,
            minutes_since_last_event=45,
            consecutive_failures=2,
            error_message="slow",
        )

        response = api_client.get(
            reverse(
                "contract-health", kwargs={"contract_id": contract.contract_id}
            )
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.data["contract_id"] == contract.contract_id
        assert response.data["status"] == "degraded"
        assert response.data["minutes_since_last_event"] == 45
