"""``/v1/contracts`` and ``/v1/webhooks``: the shapes the SDKs depend on."""
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from django.core.files.uploadedfile import SimpleUploadedFile

from soroscan.ingest.models import ContractSource, ContractVerification, WebhookSubscription
from soroscan.ingest.tests.factories import TrackedContractFactory

User = get_user_model()


@pytest.fixture
def owner(db):
    return User.objects.create_user(username="v1-owner", password="x")


@pytest.fixture
def client_for(owner):
    def _make(user=None):
        client = APIClient()
        client.force_authenticate(user or owner)
        return client

    return _make


@pytest.fixture
def anon():
    return APIClient()


@pytest.mark.django_db
class TestListContracts:
    url = reverse("v1-contracts")

    def test_shape_and_total(self, anon):
        TrackedContractFactory.create_batch(3)
        body = anon.get(self.url).json()
        assert set(body) == {"items", "pageInfo", "totalCount"}
        assert body["totalCount"] == 3
        assert {"id", "type", "verified", "label"} <= set(body["items"][0])

    def test_cursor_pagination(self, anon):
        TrackedContractFactory.create_batch(5)
        first = anon.get(self.url, {"first": 2}).json()
        assert len(first["items"]) == 2
        assert first["pageInfo"]["hasNextPage"] is True
        second = anon.get(
            self.url, {"first": 2, "after": first["pageInfo"]["endCursor"]}
        ).json()
        ids = [c["id"] for c in first["items"] + second["items"]]
        assert len(set(ids)) == 4
        assert second["pageInfo"]["hasPreviousPage"] is True

    def test_search_and_type_filters(self, anon):
        TrackedContractFactory(name="Alpha Token")
        TrackedContractFactory(name="Beta Pool")
        assert anon.get(self.url, {"search": "alpha"}).json()["totalCount"] == 1
        assert anon.get(self.url, {"type": "custom"}).json()["totalCount"] == 2
        # Kind is not recorded, so a specific kind matches nothing.
        assert anon.get(self.url, {"type": "token"}).json()["totalCount"] == 0

    def test_verified_filter(self, anon):
        verified = TrackedContractFactory()
        TrackedContractFactory()
        source = ContractSource.objects.create(
            contract=verified,
            source_file=SimpleUploadedFile("c.rs", b"fn main() {}"),
            uploaded_by=verified.owner,
        )
        ContractVerification.objects.create(
            contract=verified,
            source=source,
            status=ContractVerification.Status.VERIFIED,
        )
        yes = anon.get(self.url, {"verified": "true"}).json()
        no = anon.get(self.url, {"verified": "false"}).json()
        assert [c["id"] for c in yes["items"]] == [verified.contract_id]
        assert no["totalCount"] == 1

    def test_bad_inputs_are_400(self, anon):
        assert anon.get(self.url, {"first": "abc"}).status_code == 400
        assert anon.get(self.url, {"after": "nope"}).status_code == 400

    def test_invalid_api_key_is_401(self, anon):
        response = anon.get(self.url, HTTP_AUTHORIZATION="ApiKey definitely-wrong")
        assert response.status_code == 401


@pytest.mark.django_db
class TestWebhooks:
    collection = reverse("v1-webhooks")

    def _payload(self, contract, **extra):
        return {
            "url": "https://example.com/hook",
            "triggers": ["event.created"],
            "contractId": contract.contract_id,
            **extra,
        }

    def test_requires_authentication(self, anon):
        assert anon.get(self.collection).status_code in (401, 403)
        assert anon.post(self.collection, {}, format="json").status_code in (401, 403)

    def test_create_shows_secret_once(self, client_for, owner):
        contract = TrackedContractFactory(owner=owner)
        client = client_for()
        created = client.post(self.collection, self._payload(contract), format="json")
        assert created.status_code == 201
        body = created.json()
        assert body["secret"]
        assert body["status"] == "active"
        assert body["triggers"] == ["event.created"]
        assert body["contractId"] == contract.contract_id

        again = client.get(reverse("v1-webhook-detail", args=[body["id"]])).json()
        assert again["secret"] == ""

    def test_list_is_owner_scoped(self, client_for, owner):
        mine = TrackedContractFactory(owner=owner)
        other = TrackedContractFactory(owner=User.objects.create_user("other", password="x"))
        WebhookSubscription.objects.create(contract=mine, target_url="https://e.com/a")
        WebhookSubscription.objects.create(contract=other, target_url="https://e.com/b")
        body = client_for().get(self.collection).json()
        assert body["totalCount"] == 1
        assert body["items"][0]["url"] == "https://e.com/a"

    def test_cannot_create_on_someone_elses_contract(self, client_for):
        other = TrackedContractFactory(owner=User.objects.create_user("o2", password="x"))
        response = client_for().post(self.collection, self._payload(other), format="json")
        assert response.status_code == 404

    def test_validation(self, client_for, owner):
        contract = TrackedContractFactory(owner=owner)
        client = client_for()
        bad_url = client.post(
            self.collection, self._payload(contract, url="http://127.0.0.1/x"), format="json"
        )
        assert bad_url.status_code == 400
        bad_trigger = client.post(
            self.collection, self._payload(contract, triggers=["contract.deployed"]), format="json"
        )
        assert bad_trigger.status_code == 400
        no_contract = client.post(
            self.collection, {"url": "https://example.com/h", "triggers": ["event.created"]},
            format="json",
        )
        assert no_contract.status_code == 400

    def test_patch_and_delete(self, client_for, owner):
        contract = TrackedContractFactory(owner=owner)
        hook = WebhookSubscription.objects.create(contract=contract, target_url="https://e.com/a")
        client = client_for()
        url = reverse("v1-webhook-detail", args=[hook.id])

        paused = client.patch(url, {"status": "paused"}, format="json").json()
        assert paused["status"] == "paused"
        moved = client.patch(url, {"url": "https://e.com/new", "status": "active"}, format="json").json()
        assert moved["url"] == "https://e.com/new" and moved["status"] == "active"
        assert client.patch(url, {"status": "bogus"}, format="json").status_code == 400

        assert client.delete(url).status_code == 204
        assert client.get(url).status_code == 404

    def test_unknown_or_foreign_webhook_is_404(self, client_for):
        other = TrackedContractFactory(owner=User.objects.create_user("o3", password="x"))
        hook = WebhookSubscription.objects.create(contract=other, target_url="https://e.com/a")
        client = client_for()
        assert client.get(reverse("v1-webhook-detail", args=[hook.id])).status_code == 404
        assert client.get(reverse("v1-webhook-detail", args=["99999999"])).status_code == 404
        assert client.get(reverse("v1-webhook-detail", args=["abc"])).status_code == 404


@pytest.mark.django_db
class TestContractTypeAndCreator:
    url = reverse("v1-contracts")

    def test_unset_reports_custom(self, anon):
        TrackedContractFactory()
        item = anon.get(self.url).json()["items"][0]
        assert item["type"] == "custom"
        assert item["creator"] == ""

    def test_filter_by_type(self, anon):
        token = TrackedContractFactory(contract_type="token")
        TrackedContractFactory()
        body = anon.get(self.url, {"type": "token"}).json()
        assert [i["id"] for i in body["items"]] == [token.contract_id]
        assert body["items"][0]["type"] == "token"

    def test_custom_filter_includes_unset(self, anon):
        TrackedContractFactory(contract_type="token")
        TrackedContractFactory()
        assert anon.get(self.url, {"type": "custom"}).json()["totalCount"] == 1

    def test_filter_by_creator(self, anon):
        mine = TrackedContractFactory(creator="G" + "A" * 55)
        TrackedContractFactory()
        body = anon.get(self.url, {"creator": mine.creator}).json()
        assert [i["id"] for i in body["items"]] == [mine.contract_id]
        assert body["items"][0]["creator"] == mine.creator


@pytest.mark.django_db
class TestWebhookTest:
    def _webhook(self, owner, url="https://example.com/hook"):
        contract = TrackedContractFactory(owner=owner)
        return WebhookSubscription.objects.create(
            contract=contract, target_url=url, secret="s"
        )

    def test_queued(self, owner, client_for, monkeypatch):
        from unittest.mock import MagicMock

        monkeypatch.setattr(
            "soroscan.ingest.services.webhook_test_delivery.check_outbound_url",
            lambda u: u,
        )
        post = MagicMock()
        monkeypatch.setattr(
            "soroscan.ingest.services.webhook_test_delivery.http_requests.post", post
        )
        hook = self._webhook(owner)
        res = client_for().post(reverse("v1-webhook-test", args=[hook.id]))
        assert res.status_code == 200
        assert res.json() == {"status": "test_webhook_queued"}
        assert post.call_args.kwargs["allow_redirects"] is False

    def test_not_owner_404(self, owner, client_for, monkeypatch):
        hook = self._webhook(owner)
        other = User.objects.create_user(username="other", password="x")
        res = client_for(other).post(reverse("v1-webhook-test", args=[hook.id]))
        assert res.status_code == 404

    def test_unsafe_url_400(self, owner, client_for, monkeypatch):
        from unittest.mock import MagicMock

        post = MagicMock()
        monkeypatch.setattr(
            "soroscan.ingest.services.webhook_test_delivery.http_requests.post", post
        )
        hook = self._webhook(owner, url="http://127.0.0.1/hook")
        res = client_for().post(reverse("v1-webhook-test", args=[hook.id]))
        assert res.status_code == 400
        post.assert_not_called()


@pytest.mark.django_db
class TestGetTransaction:
    def test_found_and_unknown(self, anon):
        from soroscan.ingest.tests.factories import ContractEventFactory

        ev = ContractEventFactory(tx_hash="ab" * 32)
        res = anon.get(reverse("v1-transaction-detail", args=[ev.tx_hash]))
        assert res.status_code == 200
        body = res.json()
        assert body["hash"] == ev.tx_hash
        assert body["ledger"] == ev.ledger
        assert body["contractIds"] == [ev.contract.contract_id]
        assert body["status"] == "success"
        missing = anon.get(reverse("v1-transaction-detail", args=["nope"]))
        assert missing.status_code == 404
        assert missing.json()["code"] == "NOT_FOUND"
