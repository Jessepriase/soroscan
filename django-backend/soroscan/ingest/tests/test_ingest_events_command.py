from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from soroscan.ingest.models import ContractEvent
from soroscan.ingest.tests.factories import EventSchemaFactory


def make_event(
    *,
    ledger=100,
    event_index=0,
    event_type="swap",
    value=None,
    tx_hash=None,
):
    return SimpleNamespace(
        ledger=ledger,
        event_index=event_index,
        type=event_type,
        value=value if value is not None else {"amount": 100},
        tx_hash=tx_hash or f"{ledger:064x}",
    )


def run_command(contract, events, *extra_args):
    stdout = StringIO()
    with (
        patch(
            "soroscan.ingest.management.commands.ingest_events.SorobanServer"
        ) as server_cls,
        patch(
            "soroscan.ingest.management.commands.ingest_events.SorobanClient"
        ),
    ):
        server = server_cls.return_value
        server.get_events.return_value = SimpleNamespace(events=events)
        call_command(
            "ingest_events",
            "--contract",
            contract.contract_id,
            *extra_args,
            stdout=stdout,
        )
    return stdout.getvalue(), server


@pytest.mark.django_db
class TestIngestEventsCommand:
    def test_unknown_contract_raises_command_error(self):
        with pytest.raises(CommandError, match="does not exist"):
            call_command(
                "ingest_events",
                "--contract",
                "C" + "Z" * 55,
                stdout=StringIO(),
            )

    def test_dry_run_validates_and_does_not_persist(self, contract):
        EventSchemaFactory(
            contract=contract,
            event_type="swap",
            json_schema={
                "type": "object",
                "properties": {"amount": {"type": "number"}},
                "required": ["amount"],
            },
        )
        events = [
            make_event(ledger=100, event_index=0, value={"amount": 1}),
            make_event(ledger=101, event_index=0, value={"to": "Bob"}),
        ]

        output, server = run_command(contract, events, "--dry-run")

        assert f"Fetching events for {contract.contract_id}..." in output
        assert "Fetched 2 events." in output
        assert "[DRY RUN] Summary of fetched events:" in output
        assert "Total events found: 2" in output
        assert "status=VALID" in output
        assert "status=INVALID" in output
        assert "Dry run complete. No data persisted." in output
        assert ContractEvent.objects.filter(contract=contract).count() == 0
        server.get_events.assert_called_once_with(
            filters=[{"type": "contract", "contractIds": [contract.contract_id]}],
            pagination={"limit": 100},
        )

    def test_normal_run_persists_events_and_reports_count(self, contract):
        events = [
            make_event(
                ledger=201,
                event_index=0,
                event_type="swap",
                value={"amount": 11},
                tx_hash="a" * 64,
            ),
            make_event(
                ledger=202,
                event_index=1,
                event_type="transfer",
                value={"amount": 22},
                tx_hash="b" * 64,
            ),
        ]

        output, _ = run_command(contract, events)

        assert "Successfully processed 2 events." in output
        assert ContractEvent.objects.filter(contract=contract).count() == 2
        rows = list(
            ContractEvent.objects.filter(contract=contract).order_by("ledger")
        )
        assert [
            (row.ledger, row.event_index, row.event_type, row.payload, row.tx_hash)
            for row in rows
        ] == [
            (201, 0, "swap", {"amount": 11}, "a" * 64),
            (202, 1, "transfer", {"amount": 22}, "b" * 64),
        ]
        contract.refresh_from_db()
        assert contract.last_indexed_ledger is None

    def test_start_ledger_is_sent_when_last_indexed_ledger_is_set(self, contract):
        contract.last_indexed_ledger = 500
        contract.save(update_fields=["last_indexed_ledger"])

        _, server = run_command(contract, [], "--dry-run")

        server.get_events.assert_called_once_with(
            filters=[{"type": "contract", "contractIds": [contract.contract_id]}],
            pagination={"limit": 100},
            start_ledger=500,
        )

    def test_event_failing_schema_validation_is_reported_and_not_saved(self, contract):
        EventSchemaFactory(
            contract=contract,
            event_type="swap",
            json_schema={
                "type": "object",
                "properties": {"amount": {"type": "number"}},
                "required": ["amount"],
            },
        )
        events = [
            make_event(ledger=301, event_index=0, value={"to": "Bob"}),
            make_event(ledger=302, event_index=1, value={"amount": 5}),
        ]

        output, _ = run_command(contract, events)

        assert "Skipping invalid event #1: type='swap', ledger=301" in output
        assert "Successfully processed 1 events." in output
        rows = list(ContractEvent.objects.filter(contract=contract))
        assert len(rows) == 1
        assert rows[0].ledger == 302
        assert rows[0].event_index == 1

    def test_rpc_error_is_surfaced_as_command_error(self, contract):
        with (
            patch(
                "soroscan.ingest.management.commands.ingest_events.SorobanServer"
            ) as server_cls,
            patch(
                "soroscan.ingest.management.commands.ingest_events.SorobanClient"
            ),
        ):
            server_cls.return_value.get_events.side_effect = RuntimeError("rpc down")
            with pytest.raises(CommandError, match="Failed to fetch events: rpc down"):
                call_command(
                    "ingest_events",
                    "--contract",
                    contract.contract_id,
                    stdout=StringIO(),
                )

    def test_rerunning_does_not_create_duplicates(self, contract):
        event = make_event(ledger=401, event_index=0, value={"amount": 7})

        first_output, _ = run_command(contract, [event])
        second_output, _ = run_command(contract, [event])

        assert "Successfully processed 1 events." in first_output
        assert "Successfully processed 1 events." in second_output
        assert ContractEvent.objects.filter(contract=contract).count() == 1
        row = ContractEvent.objects.get(contract=contract)
        assert row.ledger == 401
        assert row.event_index == 0
