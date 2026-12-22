"""
Unit tests for the event deduplication helpers (issue #2149).

``build_dedup_material`` and ``compute_dedup_hash`` decide which events are
treated as duplicates, so their output must stay stable: a change in key order
or token handling would silently change every stored fingerprint.
"""

import hashlib
import json

import pytest

from soroscan.ingest.services.event_dedup import (
    SPECIAL_TOKENS,
    build_dedup_material,
    compute_dedup_hash,
    fingerprint_event,
)


class TestBuildDedupMaterialSpecialTokens:
    def test_tokens_come_from_explicit_arguments(self):
        material = build_dedup_material(
            ["event_type", "ledger", "event_index", "tx_hash"],
            event_type="transfer",
            ledger=100,
            event_index=2,
            tx_hash="abc",
        )
        assert material == {
            "event_type": "transfer",
            "ledger": 100,
            "event_index": 2,
            "tx_hash": "abc",
        }

    def test_tokens_fall_back_to_raw(self):
        raw = {"event_type": "mint", "ledger": 7, "event_index": 0, "tx_hash": "def"}
        material = build_dedup_material(sorted(SPECIAL_TOKENS), raw=raw)
        assert material == raw

    def test_explicit_arguments_take_precedence_over_raw(self):
        material = build_dedup_material(
            ["event_type", "ledger"],
            event_type="transfer",
            ledger=100,
            raw={"event_type": "mint", "ledger": 7},
        )
        assert material == {"event_type": "transfer", "ledger": 100}

    def test_zero_values_are_kept_and_do_not_fall_back(self):
        # 0 is a valid ledger / index; only None triggers the raw fallback.
        material = build_dedup_material(
            ["ledger", "event_index"],
            ledger=0,
            event_index=0,
            raw={"ledger": 99, "event_index": 99},
        )
        assert material == {"ledger": 0, "event_index": 0}

    def test_missing_tokens_give_none(self):
        material = build_dedup_material(["event_type", "tx_hash"])
        assert material == {"event_type": None, "tx_hash": None}


class TestBuildDedupMaterialPayloadFields:
    def test_fields_come_from_payload(self):
        material = build_dedup_material(
            ["amount", "to"], payload={"amount": "10", "to": "GABC", "memo": "x"}
        )
        assert material == {"amount": "10", "to": "GABC"}

    def test_fields_fall_back_to_raw_payload(self):
        material = build_dedup_material(
            ["amount", "to"], raw={"payload": {"amount": "10", "to": "GABC"}}
        )
        assert material == {"amount": "10", "to": "GABC"}

    def test_payload_takes_precedence_over_raw_payload(self):
        material = build_dedup_material(
            ["amount"],
            payload={"amount": "10"},
            raw={"payload": {"amount": "99"}},
        )
        assert material == {"amount": "10"}

    def test_payload_value_of_none_is_kept(self):
        # A key present in payload wins even if its value is None.
        material = build_dedup_material(
            ["amount"], payload={"amount": None}, raw={"payload": {"amount": "99"}}
        )
        assert material == {"amount": None}

    def test_unknown_fields_give_none(self):
        material = build_dedup_material(
            ["amount", "missing"],
            payload={"amount": "10"},
            raw={"payload": {"other": 1}},
        )
        assert material == {"amount": "10", "missing": None}

    def test_non_dict_raw_payload_is_ignored(self):
        material = build_dedup_material(["amount"], raw={"payload": "not-a-dict"})
        assert material == {"amount": None}

    def test_special_token_is_not_read_from_payload(self):
        # Tokens only come from arguments or the top level of raw.
        material = build_dedup_material(
            ["ledger"], payload={"ledger": 5}, raw={"payload": {"ledger": 6}}
        )
        assert material == {"ledger": None}

    @pytest.mark.parametrize("fields", [[], None])
    def test_empty_or_missing_field_list_gives_empty_material(self, fields):
        assert build_dedup_material(fields, payload={"amount": "1"}, ledger=1) == {}


class TestComputeDedupHash:
    def test_key_order_does_not_change_the_hash(self):
        a = {"event_type": "transfer", "ledger": 1, "amount": "10"}
        b = {"amount": "10", "ledger": 1, "event_type": "transfer"}
        assert compute_dedup_hash(a) == compute_dedup_hash(b)

    def test_nested_key_order_does_not_change_the_hash(self):
        a = {"to": {"chain": "stellar", "address": "GABC"}}
        b = {"to": {"address": "GABC", "chain": "stellar"}}
        assert compute_dedup_hash(a) == compute_dedup_hash(b)

    @pytest.mark.parametrize(
        "other",
        [
            {"event_type": "transfer", "ledger": 2},
            {"event_type": "mint", "ledger": 1},
            {"event_type": "transfer", "ledger": "1"},
            {"event_type": "transfer", "ledger": 1, "amount": None},
        ],
    )
    def test_different_material_gives_a_different_hash(self, other):
        assert compute_dedup_hash({"event_type": "transfer", "ledger": 1}) != (
            compute_dedup_hash(other)
        )

    def test_hash_is_sha256_of_sorted_json(self):
        material = {"b": 2, "a": 1}
        expected = hashlib.sha256(
            json.dumps(material, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        assert compute_dedup_hash(material) == expected
        assert len(compute_dedup_hash(material)) == 64

    def test_non_json_values_are_stringified(self):
        from decimal import Decimal

        assert compute_dedup_hash({"amount": Decimal("1.5")}) == compute_dedup_hash(
            {"amount": "1.5"}
        )

    def test_known_hash_regression_guard(self):
        # Changing this value means every stored fingerprint changes too.
        material = {
            "event_type": "transfer",
            "ledger": 123,
            "amount": "100",
            "to": "GABC",
        }
        assert (
            compute_dedup_hash(material)
            == "f58af17d26fb87ee7e6117f1d093e0a51624b2903c960cf83685d24f029f8a0b"
        )


def test_fingerprint_event_combines_material_and_hash():
    digest, material = fingerprint_event(
        ["event_type", "amount"], event_type="transfer", payload={"amount": "5"}
    )
    assert material == {"event_type": "transfer", "amount": "5"}
    assert digest == compute_dedup_hash(material)
