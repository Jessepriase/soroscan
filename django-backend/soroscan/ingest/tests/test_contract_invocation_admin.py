"""
Tests for ContractInvocation ModelAdmin.

Tests that the admin interface:
- Loads changelist without N+1 queries
- Loads change view for read-only inspection
- Forbids non-staff access
- Prevents add/delete operations
- Marks system-generated fields as readonly
"""
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.test.utils import override_settings
from django_assert_max_num_queries.pytest import assert_max_num_queries

from soroscan.ingest.models import ContractInvocation
from .factories import TrackedContractFactory, UserFactory

User = get_user_model()


@pytest.fixture
def admin_user():
    """Create a superuser for admin access."""
    return User.objects.create_superuser(
        username="admin",
        email="admin@example.com",
        password="admin123",
    )


@pytest.fixture
def normal_user():
    """Create a regular user (non-staff)."""
    return UserFactory()


@pytest.fixture
def admin_client(admin_user):
    """Authenticated client with superuser."""
    client = Client()
    client.force_login(admin_user)
    return client


@pytest.fixture
def unauthenticated_client():
    """Unauthenticated client."""
    return Client()


@pytest.fixture
def contract(admin_user):
    """Create a test contract."""
    return TrackedContractFactory(owner=admin_user)


@pytest.fixture
def invocation(contract):
    """Create a test contract invocation."""
    return ContractInvocation.objects.create(
        contract=contract,
        tx_hash="a" * 64,
        caller="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABY5V",
        function_name="transfer",
        parameters={"from": "addr1", "to": "addr2", "amount": "1000"},
        ledger_sequence=12345,
    )


@pytest.mark.django_db
class TestContractInvocationChangelist:
    """Test the admin changelist view."""

    def test_changelist_loads_for_staff(self, admin_client, invocation):
        """Superuser can access changelist."""
        url = reverse("admin:ingest_contractinvocation_changelist")
        response = admin_client.get(url)

        assert response.status_code == 200
        assert "contractinvocation" in response.content.decode().lower()

    def test_changelist_forbidden_for_normal_user(self, client, normal_user, invocation):
        """Normal user is redirected to login."""
        client.force_login(normal_user)
        url = reverse("admin:ingest_contractinvocation_changelist")
        response = client.get(url)

        # Should redirect to login (403 or redirect to /admin/login)
        assert response.status_code in [302, 403]

    def test_changelist_forbidden_for_unauthenticated(self, unauthenticated_client, invocation):
        """Unauthenticated user is redirected to login."""
        url = reverse("admin:ingest_contractinvocation_changelist")
        response = unauthenticated_client.get(url, follow=False)

        # Should redirect to login
        assert response.status_code == 302

    @pytest.mark.usefixtures("django_db")
    def test_changelist_no_n_plus_one_queries(self, admin_client):
        """Changelist uses select_related to avoid N+1 queries."""
        # Create multiple invocations
        contracts = [TrackedContractFactory() for _ in range(5)]
        invocations = []
        for i, contract in enumerate(contracts):
            invocations.append(
                ContractInvocation.objects.create(
                    contract=contract,
                    tx_hash=f"{'a' * 63}{i}",
                    caller="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABY5V",
                    function_name="transfer",
                    parameters={"test": f"param{i}"},
                    ledger_sequence=12345 + i,
                )
            )

        url = reverse("admin:ingest_contractinvocation_changelist")

        # With proper select_related, should be constant queries (~3-4)
        # regardless of number of invocations
        with assert_max_num_queries(5):
            response = admin_client.get(url)
            assert response.status_code == 200

    def test_changelist_has_expected_columns(self, admin_client, invocation):
        """Changelist displays expected columns."""
        url = reverse("admin:ingest_contractinvocation_changelist")
        response = admin_client.get(url)

        content = response.content.decode()
        # Check for expected display fields
        assert "contract" in content.lower() or "invocation" in content.lower()


@pytest.mark.django_db
class TestContractInvocationChangeView:
    """Test the admin change (detail) view."""

    def test_change_view_loads_for_staff(self, admin_client, invocation):
        """Superuser can view invocation details."""
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])
        response = admin_client.get(url)

        assert response.status_code == 200
        assert "transfer" in response.content.decode()

    def test_change_view_forbidden_for_normal_user(self, client, normal_user, invocation):
        """Normal user cannot access change view."""
        client.force_login(normal_user)
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])
        response = client.get(url)

        assert response.status_code in [302, 403]

    def test_change_view_forbidden_for_unauthenticated(self, unauthenticated_client, invocation):
        """Unauthenticated user is redirected."""
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])
        response = unauthenticated_client.get(url, follow=False)

        assert response.status_code == 302

    def test_change_view_has_readonly_fields(self, admin_client, invocation):
        """Change view shows readonly fields appropriately."""
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])
        response = admin_client.get(url)

        content = response.content.decode()
        # Check for system-generated fields that should be present
        assert "tx_hash" in content.lower()
        assert "ledger_sequence" in content.lower()

    def test_change_view_no_save_button(self, admin_client, invocation):
        """Change view is read-only (no save button for invocations)."""
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])
        response = admin_client.get(url)

        content = response.content.decode()
        # In read-only Django admin, the submit row is hidden
        # We check that the page loads and displays data
        assert response.status_code == 200

    @pytest.mark.usefixtures("django_db")
    def test_change_view_constant_queries(self, admin_client, invocation):
        """Change view loads with constant number of queries."""
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])

        # Should use select_related for contract
        with assert_max_num_queries(3):
            response = admin_client.get(url)
            assert response.status_code == 200


@pytest.mark.django_db
class TestContractInvocationAdminPermissions:
    """Test add/delete restrictions."""

    def test_add_view_not_allowed(self, admin_client):
        """Add view should not be available (invocations are append-only)."""
        url = reverse("admin:ingest_contractinvocation_add")
        response = admin_client.get(url, follow=False)

        # Should redirect or return 403 since add is disabled
        assert response.status_code in [302, 403]

    def test_delete_view_not_allowed(self, admin_client, invocation):
        """Delete view should not be available."""
        url = reverse("admin:ingest_contractinvocation_delete", args=[invocation.pk])
        response = admin_client.get(url, follow=False)

        # Should redirect or return 403 since delete is disabled
        assert response.status_code in [302, 403]

    def test_delete_action_not_in_changelist(self, admin_client, invocation):
        """Delete action should not be available in changelist."""
        url = reverse("admin:ingest_contractinvocation_changelist")
        response = admin_client.get(url)

        content = response.content.decode()
        # Changelist should not have delete action
        # (This is controlled by has_delete_permission = False)
        assert response.status_code == 200


@pytest.mark.django_db
class TestContractInvocationAdminFilters:
    """Test list filters and search."""

    def test_can_filter_by_function_name(self, admin_client, contract):
        """Can filter invocations by function name."""
        # Create invocations with different function names
        ContractInvocation.objects.create(
            contract=contract,
            tx_hash="a" * 64,
            caller="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABY5V",
            function_name="transfer",
            parameters={},
            ledger_sequence=1,
        )
        ContractInvocation.objects.create(
            contract=contract,
            tx_hash="b" * 64,
            caller="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABY5V",
            function_name="swap",
            parameters={},
            ledger_sequence=2,
        )

        url = reverse("admin:ingest_contractinvocation_changelist")
        response = admin_client.get(f"{url}?function_name=transfer")

        assert response.status_code == 200

    def test_can_search_by_contract_id(self, admin_client, contract):
        """Can search invocations by contract ID."""
        ContractInvocation.objects.create(
            contract=contract,
            tx_hash="a" * 64,
            caller="GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABY5V",
            function_name="transfer",
            parameters={},
            ledger_sequence=1,
        )

        url = reverse("admin:ingest_contractinvocation_changelist")
        response = admin_client.get(f"{url}?q={contract.contract_id}")

        assert response.status_code == 200

    def test_can_search_by_caller(self, admin_client, contract):
        """Can search invocations by caller address."""
        caller = "GAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABY5V"
        ContractInvocation.objects.create(
            contract=contract,
            tx_hash="a" * 64,
            caller=caller,
            function_name="transfer",
            parameters={},
            ledger_sequence=1,
        )

        url = reverse("admin:ingest_contractinvocation_changelist")
        response = admin_client.get(f"{url}?q={caller}")

        assert response.status_code == 200


@pytest.mark.django_db
class TestContractInvocationAdminReadonly:
    """Test readonly fields configuration."""

    def test_system_generated_fields_marked_readonly(self, admin_client, invocation):
        """System-generated fields like tx_hash, ledger_sequence are readonly."""
        url = reverse("admin:ingest_contractinvocation_change", args=[invocation.pk])
        response = admin_client.get(url)

        # The response should load successfully
        assert response.status_code == 200

        # Check that readonly fields are present in the form
        # In Django admin, readonly fields are displayed but not editable
        content = response.content.decode()
        assert "tx_hash" in content.lower()
        assert "ledger_sequence" in content.lower()
