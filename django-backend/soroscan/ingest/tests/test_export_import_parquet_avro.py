"""
Round-trip tests for the Parquet and Avro exporters and importers (issue #2146).

Events are exported, the bytes are read back with pyarrow / fastavro to check
the schema and values, and then imported into a clean database to check that
events round-trip, including the payload JSON and timestamps. Empty exports,
corrupt files and re-imports (duplicates) are covered too. No network access.
"""

import json
from datetime import datetime, timezone

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from soroscan.ingest.models import ContractEvent
from soroscan.ingest.services import export_import
from soroscan.ingest.services.export_import import (
    EXPORT_FIELDS,
    ImportResult,
    export_avro,
    export_parquet,
    import_avro,
    import_parquet,
)
from soroscan.ingest.tests.factories import ContractEventFactory, TrackedContractFactory

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")
fastavro = pytest.importorskip("fastavro")

pytestmark = pytest.mark.django_db

PAYLOADS = [
    {"amount": 100, "from": "GALICE", "to": "GBOB"},
    {"nested": {"list": [1, 2, {"x": None}], "flag": True}, "unicode": "naïve ✓"},
    {},
]
TIMESTAMPS = [
    datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc),
    datetime(2026, 6, 30, 23, 59, 59, tzinfo=timezone.utc),
    datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc),
]

# (exporter, importer, file suffix)
FORMATS = {
    "parquet": (export_parquet, import_parquet, "parquet"),
    "avro": (export_avro, import_avro, "avro"),
}


def read_parquet(path):
    table = pq.read_table(path)
    return table.schema, table.to_pylist()


def read_avro(path):
    with open(path, "rb") as f:
        reader = fastavro.reader(f)
        return reader.writer_schema, list(reader)


@pytest.fixture
def contract():
    return TrackedContractFactory()


@pytest.fixture
def events(contract):
    created = []
    for i, (payload, ts) in enumerate(zip(PAYLOADS, TIMESTAMPS)):
        created.append(
            ContractEventFactory(
                contract=contract,
                event_type=f"type_{i}",
                schema_version=i + 1 if i < 2 else None,
                payload=payload,
                payload_hash=f"{i}" * 64,
                ledger=5000 + i,
                event_index=i,
                timestamp=ts,
                tx_hash=f"{i}" * 64,
                raw_xdr=f"AAAA{i}",
                decoded_payload={"decoded": i} if i != 1 else None,
            )
        )
    return created


def snapshot(event):
    """Comparable view of an event, independent of primary keys."""
    return (
        event.contract.contract_id,
        event.event_type,
        event.schema_version,
        event.validation_status,
        event.payload,
        event.payload_hash,
        event.ledger,
        event.event_index,
        event.timestamp,
        event.tx_hash,
        event.raw_xdr,
        event.decoded_payload,
        event.decoding_status,
        event.signature_status,
    )


def db_snapshots():
    return [
        snapshot(e)
        for e in ContractEvent.objects.select_related("contract").order_by("ledger")
    ]


class TestExportedBytes:
    def test_parquet_schema_and_values(self, tmp_path, contract, events):
        path = str(tmp_path / "events.parquet")
        assert export_parquet(contract.contract_id, path) == 3

        schema, rows = read_parquet(path)
        assert schema.names == EXPORT_FIELDS
        assert schema.field("ledger").type == pa.int64()
        assert schema.field("event_index").type == pa.int32()
        assert schema.field("schema_version").type == pa.int64()
        assert schema.field("payload").type == pa.string()

        assert [r["ledger"] for r in rows] == [5000, 5001, 5002]
        first = rows[0]
        assert first["contract_id"] == contract.contract_id
        assert first["event_type"] == "type_0"
        assert first["schema_version"] == 1
        assert json.loads(first["payload"]) == PAYLOADS[0]
        assert first["timestamp"] == TIMESTAMPS[0].isoformat()
        assert first["raw_xdr"] == "AAAA0"
        assert json.loads(first["decoded_payload"]) == {"decoded": 0}
        assert json.loads(rows[1]["payload"]) == PAYLOADS[1]
        assert rows[1]["decoded_payload"] is None
        assert rows[2]["schema_version"] is None

    def test_avro_schema_and_values(self, tmp_path, contract, events):
        path = str(tmp_path / "events.avro")
        assert export_avro(contract.contract_id, path) == 3

        schema, rows = read_avro(path)
        assert schema["name"] == "ContractEvent"
        assert [f["name"] for f in schema["fields"]] == EXPORT_FIELDS
        types = {f["name"]: f["type"] for f in schema["fields"]}
        assert types["ledger"] == "long"
        assert types["event_index"] == "int"
        assert types["schema_version"] == ["null", "long"]
        assert types["decoded_payload"] == ["null", "string"]

        assert [r["ledger"] for r in rows] == [5000, 5001, 5002]
        first = rows[0]
        assert first["contract_id"] == contract.contract_id
        assert json.loads(first["payload"]) == PAYLOADS[0]
        assert first["timestamp"] == TIMESTAMPS[0].isoformat()
        assert json.loads(rows[1]["payload"]) == PAYLOADS[1]
        assert rows[1]["decoded_payload"] is None
        assert rows[2]["schema_version"] is None

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_ledger_and_date_filters(self, tmp_path, contract, events, fmt):
        exporter, _, suffix = FORMATS[fmt]
        path = str(tmp_path / f"filtered.{suffix}")
        count = exporter(contract.contract_id, path, start_ledger=5001, end_ledger=5001)
        assert count == 1
        rows = (read_parquet if fmt == "parquet" else read_avro)(path)[1]
        assert [r["ledger"] for r in rows] == [5001]

        path = str(tmp_path / f"dated.{suffix}")
        count = exporter(
            contract.contract_id, path, start_date=TIMESTAMPS[1], end_date=TIMESTAMPS[2]
        )
        assert count == 2

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_only_the_requested_contract_is_exported(
        self, tmp_path, contract, events, fmt
    ):
        ContractEventFactory(contract=TrackedContractFactory(), ledger=9999)
        exporter, _, suffix = FORMATS[fmt]
        path = str(tmp_path / f"events.{suffix}")
        assert exporter(contract.contract_id, path) == 3


class TestRoundTrip:
    @pytest.mark.parametrize("fmt", FORMATS)
    def test_events_round_trip_into_a_clean_database(
        self, tmp_path, contract, events, fmt
    ):
        exporter, importer, suffix = FORMATS[fmt]
        path = str(tmp_path / f"events.{suffix}")
        exporter(contract.contract_id, path)
        before = db_snapshots()

        ContractEvent.objects.all().delete()
        result = importer(path, ImportResult())

        assert (result.imported, result.skipped, result.errors) == (3, 0, 0)
        after = db_snapshots()
        assert after == before
        # Payload JSON and aware timestamps (with microseconds) survive.
        assert after[1][4] == PAYLOADS[1]
        assert after[0][8] == TIMESTAMPS[0]
        assert after[0][8].tzinfo is not None

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_reimport_skips_duplicates(self, tmp_path, contract, events, fmt):
        exporter, importer, suffix = FORMATS[fmt]
        path = str(tmp_path / f"events.{suffix}")
        exporter(contract.contract_id, path)

        result = importer(path, ImportResult())

        assert (result.imported, result.skipped, result.errors) == (0, 3, 0)
        assert ContractEvent.objects.count() == 3

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_dry_run_validates_without_writing(self, tmp_path, contract, events, fmt):
        exporter, importer, suffix = FORMATS[fmt]
        path = str(tmp_path / f"events.{suffix}")
        exporter(contract.contract_id, path)
        ContractEvent.objects.all().delete()

        result = importer(path, ImportResult(), dry_run=True)

        assert result.imported == 3
        assert ContractEvent.objects.count() == 0

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_rows_for_an_unknown_contract_are_reported(
        self, tmp_path, contract, events, fmt
    ):
        exporter, importer, suffix = FORMATS[fmt]
        path = str(tmp_path / f"events.{suffix}")
        exporter(contract.contract_id, path)
        ContractEvent.objects.all().delete()
        contract.delete()

        result = importer(path, ImportResult())

        assert (result.imported, result.errors) == (0, 3)
        assert "TrackedContract not found" in result.error_details[0]

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_round_trip_across_several_chunks(
        self, tmp_path, monkeypatch, contract, fmt
    ):
        # Small chunks exercise the multi-batch export and import paths
        # (export_avro used to fail once there were more than CHUNK_SIZE events).
        monkeypatch.setattr(export_import, "CHUNK_SIZE", 3)
        for i in range(8):
            ContractEventFactory(contract=contract, ledger=100 + i, event_index=0)
        exporter, importer, suffix = FORMATS[fmt]
        path = str(tmp_path / f"events.{suffix}")

        assert exporter(contract.contract_id, path) == 8
        rows = (read_parquet if fmt == "parquet" else read_avro)(path)[1]
        assert [r["ledger"] for r in rows] == list(range(100, 108))

        ContractEvent.objects.all().delete()
        result = importer(path, ImportResult())
        assert (result.imported, result.errors) == (8, 0)

    def test_avro_export_overwrites_an_existing_file(self, tmp_path, contract, events):
        path = tmp_path / "events.avro"
        path.write_bytes(b"stale bytes from an earlier run")
        assert export_avro(contract.contract_id, str(path)) == 3
        assert len(read_avro(str(path))[1]) == 3


class TestEmptyExport:
    @pytest.mark.parametrize("fmt", FORMATS)
    def test_empty_export_writes_a_valid_file_that_imports_nothing(
        self, tmp_path, contract, fmt
    ):
        exporter, importer, suffix = FORMATS[fmt]
        path = str(tmp_path / f"empty.{suffix}")

        assert exporter(contract.contract_id, path) == 0

        schema, rows = (read_parquet if fmt == "parquet" else read_avro)(path)
        assert rows == []
        names = (
            schema.names if fmt == "parquet" else [f["name"] for f in schema["fields"]]
        )
        assert names == EXPORT_FIELDS
        result = importer(path, ImportResult())
        assert (result.imported, result.skipped, result.errors) == (0, 0, 0)


class TestCorruptFile:
    @pytest.mark.parametrize("fmt", FORMATS)
    def test_importer_raises_a_value_error(self, tmp_path, fmt):
        _, importer, suffix = FORMATS[fmt]
        path = tmp_path / f"corrupt.{suffix}"
        path.write_bytes(b"this is not a valid file")
        with pytest.raises(ValueError):
            importer(str(path), ImportResult())
        assert ContractEvent.objects.count() == 0

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_truncated_file_raises_a_value_error(self, tmp_path, contract, events, fmt):
        exporter, importer, suffix = FORMATS[fmt]
        path = tmp_path / f"events.{suffix}"
        exporter(contract.contract_id, str(path))
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 2])
        ContractEvent.objects.all().delete()
        with pytest.raises((ValueError, EOFError)):
            importer(str(path), ImportResult())

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_import_command_reports_a_clear_error(self, tmp_path, fmt):
        path = tmp_path / f"corrupt.{fmt}"
        path.write_bytes(b"garbage")
        with pytest.raises(CommandError, match="Import failed"):
            call_command("import_events", file=str(path), format=fmt)

    @pytest.mark.parametrize("fmt", FORMATS)
    def test_missing_file_is_a_clear_command_error(self, tmp_path, fmt):
        with pytest.raises(CommandError, match="Import failed"):
            call_command(
                "import_events", file=str(tmp_path / f"missing.{fmt}"), format=fmt
            )
