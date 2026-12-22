"""
Database-backed tests for the admin-operation helpers (issue #2148).

Covers the resolvers, membership changes and API key rotation used by the
admin management commands. The pure parsing helpers are tested in
``test_admin_ops.py``.
"""

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory
from rest_framework import exceptions

from soroscan.authentication import APIKeyAuthentication
from soroscan.ingest.models import APIKey, Organization, OrganizationMembership
from soroscan.ingest.services.admin_ops import (
    AdminOpsError,
    add_user_to_organization,
    resolve_api_key,
    resolve_organization,
    resolve_user,
    rotate_api_key,
)

from .factories import UserFactory

pytestmark = pytest.mark.django_db

Role = OrganizationMembership.Role


@pytest.fixture
def owner():
    return UserFactory(username="owner", email="owner@example.com")


def make_org(name, owner, **kwargs):
    return Organization.objects.create(name=name, owner=owner, **kwargs)


def authenticates(key: str) -> bool:
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=f"ApiKey {key}")
    try:
        return APIKeyAuthentication().authenticate(request) is not None
    except exceptions.AuthenticationFailed:
        return False


# --- resolve_user ---


class TestResolveUser:
    def test_by_username(self):
        user = UserFactory(username="alice", email="alice@example.com")
        assert resolve_user("alice") == user

    def test_by_email_case_insensitive(self):
        user = UserFactory(username="alice", email="Alice@Example.com")
        assert resolve_user("alice@example.COM") == user

    def test_strips_whitespace(self):
        user = UserFactory(username="alice")
        assert resolve_user("  alice  ") == user

    def test_username_wins_over_another_users_email(self):
        by_username = UserFactory(username="shared@example.com", email="a@example.com")
        UserFactory(username="bob", email="shared@example.com")
        assert resolve_user("shared@example.com") == by_username

    @pytest.mark.parametrize("identifier", ["", "   ", None])
    def test_missing_identifier(self, identifier):
        with pytest.raises(AdminOpsError, match="User identifier is required"):
            resolve_user(identifier)

    def test_not_found(self):
        UserFactory(username="alice")
        with pytest.raises(AdminOpsError, match="User 'nobody' not found"):
            resolve_user("nobody")

    def test_ambiguous_email(self):
        UserFactory(username="a", email="dup@example.com")
        UserFactory(username="b", email="DUP@example.com")
        with pytest.raises(AdminOpsError, match="Multiple users match email"):
            resolve_user("dup@example.com")


# --- resolve_organization ---


class TestResolveOrganization:
    def test_by_id(self, owner):
        org = make_org("Acme", owner)
        assert resolve_organization(str(org.pk)) == org

    def test_by_slug(self, owner):
        org = make_org("Acme Corp", owner, slug="acme")
        assert resolve_organization("acme") == org

    def test_by_name_case_insensitive(self, owner):
        org = make_org("Acme Corp", owner, slug="acme")
        assert resolve_organization("acme corp") == org

    def test_numeric_slug_used_when_no_org_has_that_id(self, owner):
        org = make_org("Numbers", owner, slug="999999")
        assert resolve_organization("999999") == org

    def test_strips_whitespace(self, owner):
        org = make_org("Acme", owner, slug="acme")
        assert resolve_organization(" acme ") == org

    @pytest.mark.parametrize("identifier", ["", "  ", None])
    def test_missing_identifier(self, identifier):
        with pytest.raises(AdminOpsError, match="Organization identifier is required"):
            resolve_organization(identifier)

    def test_not_found(self, owner):
        make_org("Acme", owner)
        with pytest.raises(AdminOpsError, match="Organization 'nope' not found"):
            resolve_organization("nope")

    def test_unknown_numeric_id_not_found(self, owner):
        make_org("Acme", owner)
        with pytest.raises(AdminOpsError, match="not found"):
            resolve_organization("999999")

    def test_ambiguous_name(self, owner):
        first = make_org("Twin", owner)
        second = make_org("twin", owner)
        assert first.slug != second.slug
        with pytest.raises(AdminOpsError, match="Multiple organizations named 'TWIN'"):
            resolve_organization("TWIN")


# --- resolve_api_key ---


class TestResolveApiKey:
    def test_by_id(self, owner):
        key = APIKey.objects.create(user=owner, name="Production")
        assert resolve_api_key(key_id=key.pk) == key

    def test_unknown_id(self):
        with pytest.raises(AdminOpsError, match="API key id=999999 not found"):
            resolve_api_key(key_id=999999)

    def test_id_takes_precedence_over_username_and_name(self, owner):
        key = APIKey.objects.create(user=owner, name="Production")
        APIKey.objects.create(user=owner, name="Staging")
        assert resolve_api_key(key_id=key.pk, username="owner", name="Staging") == key

    @pytest.mark.parametrize("identifier", ["owner", "owner@example.com"])
    def test_by_username_or_email_and_name(self, owner, identifier):
        key = APIKey.objects.create(user=owner, name="Production")
        APIKey.objects.create(user=owner, name="Staging")
        assert resolve_api_key(username=identifier, name="Production") == key

    def test_name_is_scoped_to_the_user(self, owner):
        other = UserFactory(username="other")
        APIKey.objects.create(user=other, name="Production")
        key = APIKey.objects.create(user=owner, name="Production")
        assert resolve_api_key(username="owner", name="Production") == key

    @pytest.mark.parametrize(
        "kwargs", [{}, {"username": "owner"}, {"name": "Production"}]
    )
    def test_requires_id_or_username_and_name(self, owner, kwargs):
        with pytest.raises(AdminOpsError, match="Provide --id, or both --username"):
            resolve_api_key(**kwargs)

    def test_unknown_user(self):
        with pytest.raises(AdminOpsError, match="User 'ghost' not found"):
            resolve_api_key(username="ghost", name="Production")

    def test_unknown_name(self, owner):
        APIKey.objects.create(user=owner, name="Staging")
        with pytest.raises(
            AdminOpsError, match="API key named 'Production' for user 'owner' not found"
        ):
            resolve_api_key(username="owner", name="Production")

    def test_ambiguous_name(self, owner):
        APIKey.objects.create(user=owner, name="Production")
        APIKey.objects.create(user=owner, name="Production")
        with pytest.raises(AdminOpsError, match="Multiple API keys named 'Production'"):
            resolve_api_key(username="owner", name="Production")


# --- add_user_to_organization ---


class TestAddUserToOrganization:
    def test_first_add_creates_membership(self, owner):
        org = make_org("Acme", owner)
        user = UserFactory()
        membership, created, role_updated = add_user_to_organization(
            organization=org, user=user, invited_by=owner
        )
        assert created is True
        assert role_updated is False
        assert membership.role == Role.MEMBER
        assert membership.invited_by == owner
        assert (
            OrganizationMembership.objects.filter(organization=org, user=user).count()
            == 1
        )

    def test_first_add_with_role(self, owner):
        org = make_org("Acme", owner)
        membership, created, _ = add_user_to_organization(
            organization=org, user=UserFactory(), role=Role.ADMIN
        )
        assert created is True
        assert membership.role == Role.ADMIN

    def test_duplicate_add_with_same_role_is_a_no_op(self, owner):
        org = make_org("Acme", owner)
        user = UserFactory()
        first, _, _ = add_user_to_organization(organization=org, user=user)
        again, created, role_updated = add_user_to_organization(
            organization=org, user=user
        )
        assert again.pk == first.pk
        assert (created, role_updated) == (False, False)
        assert (
            OrganizationMembership.objects.filter(organization=org, user=user).count()
            == 1
        )

    def test_duplicate_add_with_new_role_updates_role(self, owner):
        org = make_org("Acme", owner)
        user = UserFactory()
        add_user_to_organization(organization=org, user=user, invited_by=owner)
        membership, created, role_updated = add_user_to_organization(
            organization=org, user=user, role=Role.ADMIN
        )
        assert (created, role_updated) == (False, True)
        membership.refresh_from_db()
        assert membership.role == Role.ADMIN
        assert membership.invited_by == owner  # unchanged by a role update

    def test_invalid_role(self, owner):
        org = make_org("Acme", owner)
        user = UserFactory()
        with pytest.raises(AdminOpsError, match="Invalid role 'superuser'"):
            add_user_to_organization(organization=org, user=user, role="superuser")
        assert not OrganizationMembership.objects.filter(
            organization=org, user=user
        ).exists()


# --- rotate_api_key ---


class TestRotateApiKey:
    def test_returns_a_new_key_and_invalidates_the_old_one(self, owner):
        api_key = APIKey.objects.create(
            user=owner, name="Production", tier=APIKey.Tier.PRO
        )
        old_value = api_key.key
        assert authenticates(old_value)

        new_value = rotate_api_key(api_key)

        assert new_value != old_value
        assert len(new_value) >= 32
        api_key.refresh_from_db()
        assert api_key.key == new_value
        assert not authenticates(old_value)
        assert authenticates(new_value)

    def test_keeps_owner_name_and_settings(self, owner):
        api_key = APIKey.objects.create(
            user=owner, name="Production", tier=APIKey.Tier.PRO
        )
        pk, quota = api_key.pk, api_key.quota_per_hour

        rotate_api_key(api_key)

        api_key.refresh_from_db()
        assert api_key.pk == pk
        assert api_key.user == owner
        assert api_key.name == "Production"
        assert api_key.tier == APIKey.Tier.PRO
        assert api_key.quota_per_hour == quota
        assert api_key.is_active is True
        assert APIKey.objects.filter(user=owner).count() == 1

    def test_each_rotation_produces_a_different_key(self, owner):
        api_key = APIKey.objects.create(user=owner, name="Production")
        values = {api_key.key, rotate_api_key(api_key), rotate_api_key(api_key)}
        assert len(values) == 3

    def test_rotation_of_a_key_resolved_by_name(self, owner):
        APIKey.objects.create(user=owner, name="Production")
        api_key = resolve_api_key(username="owner", name="Production")
        new_value = rotate_api_key(api_key)
        assert resolve_api_key(username="owner", name="Production").key == new_value


# --- error types seen by the management commands ---


def test_admin_ops_error_is_a_value_error():
    # Commands catch AdminOpsError; callers that only know ValueError still work.
    assert issubclass(AdminOpsError, ValueError)


class TestCommandErrorMapping:
    def test_add_user_to_org_reports_resolver_errors_as_command_errors(self, owner):
        make_org("Acme", owner, slug="acme")
        with pytest.raises(CommandError, match="User 'ghost' not found"):
            call_command("add_user_to_org", organization="acme", user="ghost")
        with pytest.raises(CommandError, match="Organization 'nope' not found"):
            call_command("add_user_to_org", organization="nope", user="owner")

    def test_add_user_to_org_success(self, owner):
        org = make_org("Acme", owner, slug="acme")
        user = UserFactory(username="bob")
        out = StringIO()
        call_command(
            "add_user_to_org", organization="acme", user="bob", role="admin", stdout=out
        )
        assert "Added bob to acme as admin" in out.getvalue()
        assert (
            OrganizationMembership.objects.get(organization=org, user=user).role
            == Role.ADMIN
        )

    def test_reset_api_key_reports_unknown_key_as_command_error(self):
        with pytest.raises(CommandError, match="API key id=999999 not found"):
            call_command("reset_api_key", key_id=999999, no_input=True)

    def test_reset_api_key_prints_the_new_secret_once(self, owner):
        api_key = APIKey.objects.create(user=owner, name="Production")
        old_value = api_key.key
        out = StringIO()
        call_command(
            "reset_api_key",
            username="owner",
            name="Production",
            no_input=True,
            stdout=out,
        )
        api_key.refresh_from_db()
        assert api_key.key != old_value
        assert out.getvalue().count(api_key.key) == 1
        assert old_value not in out.getvalue()
