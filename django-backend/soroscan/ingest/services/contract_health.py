"""Shared contract-health computation.

Used by both ``GET /api/ingest/contracts/{id}/health/`` and the public
``GET /v1/contracts/{id}/health`` endpoint so the two can never drift apart.
"""
from __future__ import annotations

from django.utils import timezone

from soroscan.ingest.models import ContractHealthCheck, TrackedContract


def build_contract_health(contract: TrackedContract) -> dict:
    """Return the current indexing health of ``contract`` (snake_case values).

    Uses the stored :class:`ContractHealthCheck` when one exists. Otherwise the
    contract is reported healthy, with ``minutes_since_last_event`` inferred from
    ``contract.last_event_at`` (``None`` when the contract has never emitted).
    """
    try:
        health = ContractHealthCheck.objects.get(contract=contract)
    except ContractHealthCheck.DoesNotExist:
        last_event_time = contract.last_event_at
        minutes_since = (
            int((timezone.now() - last_event_time).total_seconds() / 60)
            if last_event_time
            else None
        )
        return {
            "contract_id": contract.contract_id,
            "status": ContractHealthCheck.Status.HEALTHY.value,
            "last_event_time": last_event_time,
            "minutes_since_last_event": minutes_since,
            "abi_decode_errors_1h": 0,
            "consecutive_failures": 0,
            "error_message": "",
            "checked_at": None,
        }

    return {
        "contract_id": contract.contract_id,
        "status": health.status,
        "last_event_time": health.last_event_time,
        "minutes_since_last_event": health.minutes_since_last_event,
        "abi_decode_errors_1h": health.abi_decode_errors_1h,
        "consecutive_failures": health.consecutive_failures,
        "error_message": health.error_message,
        "checked_at": health.checked_at,
    }
