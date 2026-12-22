from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from soroscan.ingest.models import WebhookDeadLetter
from soroscan.ingest.tests.factories import WebhookDeadLetterFactory

User = get_user_model()


@pytest.mark.django_db
class TestWebhookDeadLetterAdminActions:
    def setup_method(self):
        self.client = Client()
        self.superuser = User.objects.create_superuser(
            username="dlq-admin",
            email="dlq-admin@example.com",
            password="password123",
        )
        self.client.force_login(self.superuser)
        self.changelist_url = reverse("admin:ingest_webhookdeadletter_changelist")

    def _run_action(self, action, entries):
        return self.client.post(
            self.changelist_url,
            {
                "action": action,
                "_selected_action": [str(entry.pk) for entry in entries],
            },
            follow=True,
        )

    def _messages(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    @patch("soroscan.ingest.tasks.replay_dead_letter.delay")
    def test_replay_only_selected_unresolved_entries(self, mock_delay):
        selected_unresolved = WebhookDeadLetterFactory(resolved=False)
        selected_resolved = WebhookDeadLetterFactory(resolved=True)
        unselected_unresolved = WebhookDeadLetterFactory(resolved=False)

        response = self._run_action(
            "replay_dead_letters", [selected_unresolved, selected_resolved]
        )

        assert response.status_code == 200
        mock_delay.assert_called_once_with(selected_unresolved.pk)
        assert "Queued 1 dead-letter replays." in self._messages(response)
        selected_unresolved.refresh_from_db()
        selected_resolved.refresh_from_db()
        unselected_unresolved.refresh_from_db()
        assert selected_unresolved.resolved is False
        assert selected_resolved.resolved is True
        assert unselected_unresolved.resolved is False

    @patch("soroscan.ingest.tasks.replay_dead_letter.delay")
    def test_replay_skips_entries_without_event(self, mock_delay):
        entry = WebhookDeadLetterFactory(event=None, resolved=False)

        response = self._run_action("replay_dead_letters", [entry])

        assert response.status_code == 200
        mock_delay.assert_not_called()
        assert "Queued 0 dead-letter replays." in self._messages(response)

    @patch("soroscan.ingest.tasks.replay_dead_letter.delay")
    def test_replay_failure_does_not_stop_other_entries(self, mock_delay):
        failing = WebhookDeadLetterFactory(resolved=False)
        succeeding = WebhookDeadLetterFactory(resolved=False)

        def delay_side_effect(dead_letter_id):
            if dead_letter_id == failing.pk:
                raise RuntimeError("broker unavailable")

        mock_delay.side_effect = delay_side_effect

        response = self._run_action("replay_dead_letters", [failing, succeeding])

        assert response.status_code == 200
        assert {call.args[0] for call in mock_delay.call_args_list} == {
            failing.pk,
            succeeding.pk,
        }
        messages = self._messages(response)
        assert "Queued 1 dead-letter replays. Failed to queue 1." in messages

    def test_mark_resolved_updates_only_selected_entries(self):
        selected = WebhookDeadLetterFactory.create_batch(2, resolved=False)
        unselected = WebhookDeadLetterFactory(resolved=False)
        original_timestamps = {
            entry.pk: entry.created_at for entry in [*selected, unselected]
        }

        response = self._run_action("mark_resolved", selected)

        assert response.status_code == 200
        assert "Marked 2 entries as resolved." in self._messages(response)
        for entry in selected:
            entry.refresh_from_db()
            assert entry.resolved is True
            assert entry.created_at == original_timestamps[entry.pk]
        unselected.refresh_from_db()
        assert unselected.resolved is False
        assert unselected.created_at == original_timestamps[unselected.pk]

    @pytest.mark.parametrize("action", ["replay_dead_letters", "mark_resolved"])
    def test_non_staff_user_cannot_run_actions(self, action):
        self.client.logout()
        regular_user = User.objects.create_user(
            username="dlq-regular",
            email="dlq-regular@example.com",
            password="password123",
        )
        self.client.force_login(regular_user)
        entry = WebhookDeadLetterFactory(resolved=False)

        with patch("soroscan.ingest.tasks.replay_dead_letter.delay") as mock_delay:
            response = self.client.post(
                self.changelist_url,
                {
                    "action": action,
                    "_selected_action": [str(entry.pk)],
                },
            )

        assert response.status_code == 302
        assert "/admin/login/" in response["Location"]
        mock_delay.assert_not_called()
        entry.refresh_from_db()
        assert entry.resolved is False

    def test_actions_not_available_to_non_staff_changelist(self):
        self.client.logout()
        regular_user = User.objects.create_user(
            username="dlq-regular-2",
            email="dlq-regular-2@example.com",
            password="password123",
        )
        self.client.force_login(regular_user)
        WebhookDeadLetterFactory(resolved=False)

        response = self.client.get(self.changelist_url)

        assert response.status_code == 302
        assert "/admin/login/" in response["Location"]
        assert WebhookDeadLetter.objects.count() == 1
