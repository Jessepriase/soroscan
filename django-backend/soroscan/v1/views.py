"""
Public v1 API views consumed by the TypeScript SDK.

These endpoints return the cursor-based pagination shape expected by
@soroscan/sdk while sourcing data from the ingest models.
"""
from __future__ import annotations

import logging

from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

from soroscan.ingest.models import (
    ContractEvent,
    ContractVerification,
    TrackedContract,
    WebhookDeadLetter,
    WebhookSubscription,
)
from soroscan.ingest.serializers import (
    RecordEventsBatchRequestSerializer,
    _is_valid_account_address,
)
from soroscan.ingest.stellar_client import (
    SorobanClient,
    decode_total_events_from_result_xdr,
)
from soroscan.ingest.telemetry import tracer
from soroscan.ingest.url_safety import UnsafeOutboundURL, check_outbound_url
from soroscan.ingest.services.contract_health import build_contract_health
from soroscan.ingest.services.webhook_replay import create_replay_job
from soroscan.ingest.services.webhook_test_delivery import send_test_webhook
from soroscan.throttles import IngestRateThrottle

logger = logging.getLogger(__name__)

TAG = "Public API (v1)"

ErrorBody = inline_serializer(
    name="V1ErrorBody",
    fields={"code": serializers.CharField(), "message": serializers.CharField()},
)
PageInfo = inline_serializer(
    name="V1PageInfo",
    fields={
        "hasNextPage": serializers.BooleanField(),
        "hasPreviousPage": serializers.BooleanField(),
        "startCursor": serializers.CharField(allow_null=True),
        "endCursor": serializers.CharField(allow_null=True),
    },
)
EventItem = inline_serializer(
    name="V1Event",
    fields={
        "id": serializers.CharField(),
        "ledger": serializers.IntegerField(),
        "ledgerClosedAt": serializers.DateTimeField(allow_null=True),
        "txHash": serializers.CharField(),
        "contractId": serializers.CharField(),
        "type": serializers.CharField(),
        "topics": serializers.ListField(child=serializers.DictField()),
        "value": serializers.JSONField(),
        "inSuccessfulContractCall": serializers.BooleanField(),
        "pagingToken": serializers.CharField(),
    },
)
ContractItem = inline_serializer(
    name="V1Contract",
    fields={
        "id": serializers.CharField(),
        "network": serializers.CharField(),
        "type": serializers.ChoiceField(choices=["token", "nft", "dex", "lending", "custom"]),
        "wasmHash": serializers.CharField(),
        "creator": serializers.CharField(),
        "createdAt": serializers.DateTimeField(allow_null=True),
        "createdLedger": serializers.IntegerField(),
        "lastActivityAt": serializers.DateTimeField(allow_null=True),
        "totalEvents": serializers.IntegerField(),
        "spec": serializers.JSONField(allow_null=True),
        "verified": serializers.BooleanField(),
        "verifiedAt": serializers.DateTimeField(allow_null=True),
        "sourceCode": serializers.CharField(allow_null=True),
        "label": serializers.CharField(),
    },
)
WebhookItem = inline_serializer(
    name="V1Webhook",
    fields={
        "id": serializers.CharField(),
        "url": serializers.URLField(),
        "triggers": serializers.ListField(child=serializers.CharField()),
        "contractId": serializers.CharField(),
        "status": serializers.ChoiceField(choices=["active", "paused", "failed"]),
        "secret": serializers.CharField(),
        "createdAt": serializers.DateTimeField(allow_null=True),
        "lastDeliveredAt": serializers.DateTimeField(allow_null=True),
        "failureCount": serializers.IntegerField(),
    },
)
TransactionItem = inline_serializer(
    name="V1Transaction",
    fields={
        "hash": serializers.CharField(),
        "ledger": serializers.IntegerField(),
        "createdAt": serializers.DateTimeField(allow_null=True),
        "sourceAccount": serializers.CharField(),
        "fee": serializers.CharField(),
        "status": serializers.CharField(),
        "operationCount": serializers.IntegerField(),
        "envelopeXdr": serializers.CharField(),
        "resultXdr": serializers.CharField(),
        "metaXdr": serializers.CharField(),
        "contractIds": serializers.ListField(child=serializers.CharField()),
    },
)


def _page(name, item):
    return inline_serializer(
        name=name,
        fields={
            "items": type(item)(many=True),
            "pageInfo": PageInfo,
            "totalCount": serializers.IntegerField(),
        },
    )


_FIRST = OpenApiParameter("first", int, description="Page size, clamped to 0..200 (default 20).")
_AFTER = OpenApiParameter("after", str, description="Return items after this cursor.")
_BEFORE = OpenApiParameter("before", str, description="Return items before this cursor.")


def _isoformat(value) -> str | None:
    if value is None:
        return None
    text = value.isoformat()
    if text.endswith("+00:00"):
        return text.replace("+00:00", "Z")
    return text


def _event_to_sdk(event: ContractEvent) -> dict:
    return {
        "id": str(event.id),
        "ledger": event.ledger,
        "ledgerClosedAt": _isoformat(event.timestamp),
        "txHash": event.tx_hash,
        "contractId": event.contract.contract_id,
        "type": event.event_type,
        "topics": [{"type": "symbol", "value": event.event_type}],
        "value": event.payload,
        "inSuccessfulContractCall": True,
        "pagingToken": f"{event.ledger}-{event.event_index}",
    }


def _contract_to_sdk(contract: TrackedContract) -> dict:
    verification = ContractVerification.objects.filter(contract=contract).first()
    return {
        "id": contract.contract_id,
        "network": contract.network,
        "type": contract.contract_type or "custom",
        "wasmHash": "",
        "creator": contract.creator or "",
        "createdAt": _isoformat(contract.created_at),
        "createdLedger": contract.last_indexed_ledger or 0,
        "lastActivityAt": _isoformat(contract.last_event_at),
        "totalEvents": contract.events.count(),
        "spec": None,
        "verified": (
            verification is not None
            and verification.status == ContractVerification.Status.VERIFIED
        ),
        "verifiedAt": _isoformat(verification.verified_at) if verification else None,
        "sourceCode": None,
        "label": contract.name,
    }


MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 20


def _parse_first(raw):
    """Read and bounds-check the ``first`` page-size parameter.

    Returns ``DEFAULT_PAGE_SIZE`` when the parameter is absent. A value that
    is not an integer is rejected with ``ValueError`` (the caller turns this
    into HTTP 400) rather than silently falling back to the default, so a
    caller who asks for a bad page size is told instead of quietly getting a
    differently sized page than requested.

    Out-of-range values are clamped into ``0..MAX_PAGE_SIZE`` rather than
    rejected, preserving the endpoint's long-standing contract with the
    TypeScript SDK: ``first=9999`` returns ``MAX_PAGE_SIZE`` rows and
    ``first=0`` (or a negative value) returns an empty page. Clamping keeps
    existing integrations working while still bounding the query.
    """
    if raw is None:
        return DEFAULT_PAGE_SIZE
    try:
        first = int(raw)
    except (TypeError, ValueError):
        raise ValueError("first must be a valid integer.")
    return max(0, min(first, MAX_PAGE_SIZE))


class _InvalidCursor(ValueError):
    """Raised when an ``after``/``before`` cursor is malformed."""

    def __init__(self, cursor_name: str):
        super().__init__(f"Invalid {cursor_name} cursor")
        self.cursor_name = cursor_name


def _parse_cursor_values(after, before) -> dict[str, tuple[int, int]]:
    """Parse ``ledger-event_index`` cursors into ``{name: (ledger, index)}``.

    ``None`` cursors are skipped. A malformed cursor (not a string, not two
    dash-separated integers, or negative) raises :class:`_InvalidCursor`.
    """
    cursor_values: dict[str, tuple[int, int]] = {}
    for cursor_name, cursor in (("after", after), ("before", before)):
        if cursor is None:
            continue
        try:
            ledger, event_index = (int(value) for value in cursor.split("-", 1))
        except (ValueError, TypeError, AttributeError):
            raise _InvalidCursor(cursor_name)
        if ledger < 0 or event_index < 0:
            raise _InvalidCursor(cursor_name)
        cursor_values[cursor_name] = (ledger, event_index)
    return cursor_values


def _invalid_argument(message: str) -> Response:
    return Response(
        {"code": "INVALID_ARGUMENT", "message": message},
        status=status.HTTP_400_BAD_REQUEST,
    )


def _invalid_cursor_response(exc: _InvalidCursor) -> Response:
    return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)


def _paginate_events(
    base_queryset, first: int, cursor_values: dict[str, tuple[int, int]]
) -> dict:
    """Build the SDK ``{items, pageInfo, totalCount}`` body for an event queryset.

    ``base_queryset`` carries every filter except the cursors; ``totalCount`` is
    its size before cursor slicing. Events are ordered newest first
    (``-ledger, -event_index, -id``); ``after`` returns older events and
    ``before`` newer ones. Shared by ``list_events``, the per-contract events
    endpoint and ``events_by_contracts`` so they paginate identically.
    """
    total = base_queryset.count()

    queryset = base_queryset.order_by("-ledger", "-event_index", "-id")
    if "after" in cursor_values:
        ledger, event_index = cursor_values["after"]
        queryset = queryset.filter(
            Q(ledger__lt=ledger) | Q(ledger=ledger, event_index__lt=event_index)
        )
    if "before" in cursor_values:
        ledger, event_index = cursor_values["before"]
        queryset = queryset.filter(
            Q(ledger__gt=ledger) | Q(ledger=ledger, event_index__gt=event_index)
        )

    page_events = list(queryset[: first + 1])
    has_more_in_range = len(page_events) > first
    events = page_events[:first]

    if events:
        start_event = events[0]
        end_event = events[-1]
        has_previous_page = base_queryset.filter(
            Q(ledger__gt=start_event.ledger)
            | Q(
                ledger=start_event.ledger,
                event_index__gt=start_event.event_index,
            )
        ).exists()
        has_next_page = base_queryset.filter(
            Q(ledger__lt=end_event.ledger)
            | Q(
                ledger=end_event.ledger,
                event_index__lt=end_event.event_index,
            )
        ).exists()
    else:
        has_previous_page = False
        has_next_page = False
        if "after" in cursor_values:
            ledger, event_index = cursor_values["after"]
            has_previous_page = base_queryset.filter(
                Q(ledger__gt=ledger) | Q(ledger=ledger, event_index__gt=event_index)
            ).exists()
        if "before" in cursor_values:
            ledger, event_index = cursor_values["before"]
            has_next_page = base_queryset.filter(
                Q(ledger__lt=ledger) | Q(ledger=ledger, event_index__lt=event_index)
            ).exists()

    if first == 0:
        has_next_page = has_more_in_range

    items = [_event_to_sdk(event) for event in events]

    return {
        "items": items,
        "pageInfo": {
            "hasNextPage": has_next_page,
            "hasPreviousPage": has_previous_page,
            "startCursor": items[0]["pagingToken"] if items else None,
            "endCursor": items[-1]["pagingToken"] if items else None,
        },
        "totalCount": total,
    }


@extend_schema(
    tags=[TAG],
    summary="List events",
    parameters=[
        _FIRST,
        _AFTER,
        _BEFORE,
        OpenApiParameter("contractId", str, description="Filter by contract ID."),
        OpenApiParameter("eventType", str, description="Filter by event type."),
    ],
    responses={200: _page("V1EventPage", EventItem), 400: ErrorBody},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def list_events(request):
    """
    List contract events in the cursor-based shape expected by the TypeScript SDK.

    Query params:
    - first (int) - Maximum items to return. Values outside ``0..200`` are
      clamped into range (``first=9999`` returns 200, ``first=0`` returns an
      empty page); the default is 20. A non-integer value is rejected with 400.
    - after (string) - Return events after this ledger-event_index cursor
    - before (string) - Return events before this ledger-event_index cursor
    - contractId (string) - Filter by Soroban contract ID
    - eventType (string) - Filter by event type label

    - 200: Paginated event list with pageInfo cursors
    - 400: ``first`` was not a valid integer, or a cursor was malformed
    """
    try:
        first = _parse_first(request.query_params.get("first"))
    except ValueError as exc:
        return _invalid_argument(str(exc))

    queryset = ContractEvent.objects.select_related("contract")

    contract_id = request.query_params.get("contractId")
    if contract_id:
        queryset = queryset.filter(contract__contract_id=contract_id)

    event_type = request.query_params.get("eventType")
    if event_type:
        queryset = queryset.filter(event_type=event_type)

    try:
        cursor_values = _parse_cursor_values(
            request.query_params.get("after"), request.query_params.get("before")
        )
    except _InvalidCursor as exc:
        return _invalid_cursor_response(exc)

    return Response(_paginate_events(queryset, first, cursor_values))


@extend_schema(
    tags=[TAG],
    summary="List events for a contract",
    parameters=[
        _FIRST, _AFTER, _BEFORE,
        OpenApiParameter("contract_id", str, OpenApiParameter.PATH),
        OpenApiParameter("eventType", str, description="Filter by event type."),
    ],
    responses={200: _page("V1ContractEventPage", EventItem), 400: ErrorBody, 404: ErrorBody},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def list_contract_events(request, contract_id: str):
    """
    List events for one contract, newest first (``GET /v1/contracts/{id}/events``).

    Paginates exactly like ``GET /v1/events`` (shared helpers).

    Query params: ``first`` (default 20, clamped to ``0..200``), ``after``,
    ``before`` (``ledger-event_index`` cursors) and ``eventType``.

    - 200: Paginated event list with pageInfo cursors
    - 400: ``first`` was not a valid integer, or a cursor was malformed
    - 404: Contract not found
    """
    contract = TrackedContract.objects.filter(contract_id=contract_id).first()
    if contract is None:
        return _contract_not_found()

    try:
        first = _parse_first(request.query_params.get("first"))
    except ValueError as exc:
        return _invalid_argument(str(exc))

    queryset = ContractEvent.objects.select_related("contract").filter(contract=contract)

    event_type = request.query_params.get("eventType")
    if event_type:
        queryset = queryset.filter(event_type=event_type)

    try:
        cursor_values = _parse_cursor_values(
            request.query_params.get("after"), request.query_params.get("before")
        )
    except _InvalidCursor as exc:
        return _invalid_cursor_response(exc)

    return Response(_paginate_events(queryset, first, cursor_values))


MAX_BY_CONTRACTS = 10


def _int_param(name: str, raw):
    """Strictly read an optional integer from a JSON body (no bools/floats)."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise ValueError(f"{name} must be a valid integer.")
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a valid integer.")


@extend_schema(
    tags=[TAG],
    summary="List events for several contracts",
    request=inline_serializer(
        name="V1EventsByContractsRequest",
        fields={
            "contractIds": serializers.ListField(child=serializers.CharField()),
            "eventType": serializers.CharField(required=False),
            "startLedger": serializers.IntegerField(required=False),
            "endLedger": serializers.IntegerField(required=False),
            "first": serializers.IntegerField(required=False),
            "after": serializers.CharField(required=False),
            "before": serializers.CharField(required=False),
        },
    ),
    responses={200: _page("V1EventsByContractsPage", EventItem), 400: ErrorBody},
)
@api_view(["POST"])
@permission_classes([AllowAny])
def events_by_contracts(request):
    """
    Fetch events for several contracts in one request (``POST /v1/events/by-contracts``).

    Body (``GetEventsByContractsParams``, camelCase):
    - contractIds (string[]) - required, 1..10 distinct contract IDs
      (duplicates are ignored)
    - eventType (string) - optional event type filter
    - startLedger / endLedger (int) - optional inclusive ledger range
    - first (int) - page size, default 20, clamped to ``0..200``
      (``pageSize`` is accepted as an alias when ``first`` is absent)
    - after / before (string) - ``ledger-event_index`` cursors

    Offset pagination (``page`` > 1) is not supported; use ``after``/``before``.
    Contract IDs that are not tracked simply contribute no events.

    - 200: ``{items, pageInfo, totalCount}`` (same shape as ``GET /v1/events``)
    - 400: ``INVALID_ARGUMENT`` for a missing/empty/oversized ``contractIds``,
      bad types or ranges, or a malformed cursor
    """
    body = request.data
    if not isinstance(body, dict):
        return _invalid_argument("Request body must be a JSON object.")

    raw_ids = body.get("contractIds")
    if raw_ids is None:
        return _invalid_argument("contractIds is required.")
    if not isinstance(raw_ids, list):
        return _invalid_argument("contractIds must be an array of contract IDs.")
    if any(not isinstance(item, str) or not item.strip() for item in raw_ids):
        return _invalid_argument("contractIds must contain only non-empty strings.")

    contract_ids = list(dict.fromkeys(item.strip() for item in raw_ids))
    if not contract_ids:
        return _invalid_argument("contractIds must contain at least one contract ID.")
    if len(contract_ids) > MAX_BY_CONTRACTS:
        return _invalid_argument(
            f"contractIds must contain at most {MAX_BY_CONTRACTS} contract IDs."
        )

    event_type = body.get("eventType")
    if event_type is not None and not isinstance(event_type, str):
        return _invalid_argument("eventType must be a string.")

    try:
        start_ledger = _int_param("startLedger", body.get("startLedger"))
        end_ledger = _int_param("endLedger", body.get("endLedger"))
        page = _int_param("page", body.get("page"))
        raw_first = body.get("first")
        if raw_first is None:
            raw_first = body.get("pageSize")
        raw_first = _int_param("first", raw_first)
        first = _parse_first(raw_first)
    except ValueError as exc:
        return _invalid_argument(str(exc))

    if page is not None and page != 1:
        return _invalid_argument(
            "Offset pagination is not supported; use the after/before cursors."
        )
    if start_ledger is not None and start_ledger < 0:
        return _invalid_argument("startLedger must not be negative.")
    if end_ledger is not None and end_ledger < 0:
        return _invalid_argument("endLedger must not be negative.")
    if start_ledger is not None and end_ledger is not None and start_ledger > end_ledger:
        return _invalid_argument("startLedger must not be greater than endLedger.")

    queryset = ContractEvent.objects.select_related("contract").filter(
        contract__contract_id__in=contract_ids
    )
    if event_type:
        queryset = queryset.filter(event_type=event_type)
    if start_ledger is not None:
        queryset = queryset.filter(ledger__gte=start_ledger)
    if end_ledger is not None:
        queryset = queryset.filter(ledger__lte=end_ledger)

    try:
        cursor_values = _parse_cursor_values(body.get("after"), body.get("before"))
    except _InvalidCursor as exc:
        return _invalid_cursor_response(exc)

    return Response(_paginate_events(queryset, first, cursor_values))


def _contract_not_found() -> Response:
    return Response(
        {"code": "NOT_FOUND", "message": "Contract not found"},
        status=status.HTTP_404_NOT_FOUND,
    )


@extend_schema(
    tags=[TAG],
    summary="Get a contract",
    operation_id="v1_contracts_get",
    responses={200: ContractItem, 404: ErrorBody},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def get_contract(request, contract_id: str):
    """
    Retrieve a single tracked contract for the TypeScript SDK.

    - 200: Contract metadata and activity summary
    - 404: Contract not found
    """
    try:
        contract = TrackedContract.objects.get(contract_id=contract_id)
    except TrackedContract.DoesNotExist:
        return _contract_not_found()
    return Response(_contract_to_sdk(contract))


def _health_to_sdk(health: dict) -> dict:
    """Map ``build_contract_health`` output to the SDK ``ContractHealth`` shape.

    The SDK reports ``healthy`` or ``unhealthy``; the internal ``degraded`` and
    ``failed`` states both surface as ``unhealthy`` (the reason is in
    ``errorMessage``).
    """
    return {
        "contractId": health["contract_id"],
        "status": "healthy" if health["status"] == "healthy" else "unhealthy",
        "lastEventTime": _isoformat(health["last_event_time"]),
        "minutesSinceLastEvent": health["minutes_since_last_event"],
        "abiDecodeErrors1h": health["abi_decode_errors_1h"],
        "consecutiveFailures": health["consecutive_failures"],
        "errorMessage": health["error_message"],
        "checkedAt": _isoformat(health["checked_at"]),
    }


@extend_schema(
    tags=[TAG],
    summary="Get contract health",
    parameters=[OpenApiParameter("contract_id", str, OpenApiParameter.PATH)],
    responses={
        200: inline_serializer(
            name="V1ContractHealth",
            fields={
                "contractId": serializers.CharField(),
                "status": serializers.ChoiceField(choices=["healthy", "unhealthy"]),
                "lastEventTime": serializers.DateTimeField(allow_null=True),
                "minutesSinceLastEvent": serializers.IntegerField(allow_null=True),
                "abiDecodeErrors1h": serializers.IntegerField(),
                "consecutiveFailures": serializers.IntegerField(),
                "errorMessage": serializers.CharField(allow_null=True),
                "checkedAt": serializers.DateTimeField(allow_null=True),
            },
        ),
        404: ErrorBody,
    },
)
@api_view(["GET"])
@permission_classes([AllowAny])
def get_contract_health(request, contract_id: str):
    """
    Indexing health of a contract (``GET /v1/contracts/{id}/health``).

    Reuses the same computation as ``/api/ingest/contracts/{id}/health/`` and
    returns the SDK ``ContractHealth`` camelCase shape.

    - 200: Contract health
    - 404: Contract not found
    """
    contract = TrackedContract.objects.filter(contract_id=contract_id).first()
    if contract is None:
        return _contract_not_found()
    return Response(_health_to_sdk(build_contract_health(contract)))


def _dead_letter_entitlement_q(user) -> Q:
    """
    Lookup matching the dead letters a non-staff user is allowed to act on.

    A caller is entitled to a dead letter when they own the contract behind
    its subscription, or belong to the contract's team/organization.
    """
    return (
        Q(subscription__contract__owner=user)
        | Q(subscription__contract__team__memberships__user=user)
        | Q(subscription__contract__organization__memberships__user=user)
    )


@extend_schema(
    tags=[TAG],
    summary="Bulk replay dead-letter webhooks",
    request=inline_serializer(
        name="V1BulkReplayRequest",
        fields={"dead_letter_ids": serializers.ListField(child=serializers.IntegerField())},
    ),
    responses={
        202: inline_serializer(
            name="V1BulkReplayResponse",
            fields={
                "message": serializers.CharField(),
                "job_ids": serializers.ListField(child=serializers.IntegerField()),
            },
        ),
        400: OpenApiTypes.OBJECT,
        403: OpenApiTypes.OBJECT,
    },
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def bulk_replay_dead_letters(request):
    """
    Bulk replay dead-letter webhooks.

    Expected payload: ``{"dead_letter_ids": [1, 2, 3]}``

    Restricted to staff or to users entitled to the affected subscriptions
    (contract owner, team member, or organization member). A non-staff caller
    who references a dead letter belonging to another tenant is rejected with
    ``403`` rather than having those ids silently skipped, so a cross-tenant
    replay attempt can never be mistaken for success.
    """
    dead_letter_ids = request.data.get("dead_letter_ids", [])
    if not isinstance(dead_letter_ids, list) or not dead_letter_ids:
        return Response(
            {"error": "A non-empty list of dead_letter_ids is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Normalise to ints up front so the entitlement/ownership checks below
    # operate on the same values the ORM will filter against.
    try:
        requested_ids = {int(dead_letter_id) for dead_letter_id in dead_letter_ids}
    except (TypeError, ValueError):
        return Response(
            {"error": "dead_letter_ids must be a list of integers."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    is_staff = bool(request.user.is_staff)

    if not is_staff:
        # Reject any request that reaches for a dead letter outside the
        # caller's tenant before creating a single replay job.
        entitled_ids = set(
            WebhookDeadLetter.objects.filter(id__in=requested_ids)
            .filter(_dead_letter_entitlement_q(request.user))
            .values_list("id", flat=True)
        )
        existing_ids = set(
            WebhookDeadLetter.objects.filter(id__in=requested_ids).values_list(
                "id", flat=True
            )
        )
        if existing_ids - entitled_ids:
            return Response(
                {
                    "error": "You do not have permission to replay one or more "
                    "of the requested dead letters."
                },
                status=status.HTTP_403_FORBIDDEN,
            )

    dead_letters = WebhookDeadLetter.objects.filter(
        id__in=requested_ids, resolved=False
    ).select_related("subscription", "event")

    if not is_staff:
        dead_letters = dead_letters.filter(
            _dead_letter_entitlement_q(request.user)
        ).distinct()

    jobs_created = []
    for dl in dead_letters:
        if dl.event:
            # Leverage the existing replay job creation logic
            job = create_replay_job(
                subscription=dl.subscription,
                requested_by=request.user,
                contract_id=dl.subscription.contract.contract_id,
                event_type=dl.event.event_type,
                limit=1,
            )
            jobs_created.append(job.pk)

            # Optionally mark as resolved or pending
            dl.resolved = True
            dl.resolution_note = f"Enqueued replay job {job.pk}"
            dl.save(update_fields=["resolved", "resolution_note"])

    return Response({
        "message": f"Successfully queued {len(jobs_created)} replay jobs.",
        "job_ids": jobs_created
    }, status=status.HTTP_202_ACCEPTED)


@extend_schema(
    tags=[TAG],
    summary="Queue a dead-letter replay (staff only)",
    request=inline_serializer(
        name="V1DlqReplayRequest",
        fields={
            "delivery_ids": serializers.ListField(
                child=serializers.IntegerField(), required=False
            ),
            "contract_id": serializers.CharField(required=False),
        },
    ),
    responses={
        202: inline_serializer(
            name="V1DlqReplayResponse",
            fields={
                "message": serializers.CharField(),
                "task_id": serializers.CharField(),
                "delivery_ids": serializers.ListField(
                    child=serializers.IntegerField(), allow_null=True
                ),
                "contract_id": serializers.CharField(allow_null=True),
            },
        ),
        400: OpenApiTypes.OBJECT,
        403: OpenApiTypes.OBJECT,
    },
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def replay_dlq_webhooks(request):
    """
    Re-queue dead-lettered webhook deliveries in bulk (issue #1406).

    Accepts either an explicit ``delivery_ids`` list or a ``contract_id`` to
    replay every dead-lettered delivery for one contract:

    ``{"delivery_ids": [1, 2, 3]}`` or ``{"contract_id": "C..."}``

    The work is handed to the ``replay_dead_letter_webhooks`` Celery task and
    the request returns as soon as it is queued.
    """
    if not request.user.is_staff:
        return Response(
            {"error": "Admin access required"},
            status=status.HTTP_403_FORBIDDEN,
        )

    from soroscan.ingest.tasks import replay_dead_letter_webhooks

    delivery_ids = request.data.get("delivery_ids")
    contract_id = request.data.get("contract_id")

    if delivery_ids is not None and not isinstance(delivery_ids, list):
        return Response(
            {"error": "delivery_ids must be a list of delivery log ids."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if contract_id is not None and not isinstance(contract_id, str):
        return Response(
            {"error": "contract_id must be a string."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not delivery_ids and not contract_id:
        return Response(
            {"error": "Provide either delivery_ids or contract_id."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    async_result = replay_dead_letter_webhooks.delay(
        delivery_ids=delivery_ids,
        contract_id=contract_id,
    )

    return Response(
        {
            "message": "Dead-letter replay queued.",
            "task_id": str(async_result.id),
            "delivery_ids": delivery_ids,
            "contract_id": contract_id,
        },
        status=status.HTTP_202_ACCEPTED,
    )


# ---------------------------------------------------------------------------
# Contracts list
# ---------------------------------------------------------------------------


def _bool_param(raw):
    if raw is None:
        return None
    return str(raw).strip().lower() in {"1", "true", "yes"}


@extend_schema(
    tags=[TAG],
    summary="List contracts",
    operation_id="v1_contracts_list",
    parameters=[
        _FIRST,
        _AFTER,
        _BEFORE,
        OpenApiParameter("search", str, description="Partial name or contract ID."),
        OpenApiParameter("verified", bool),
        OpenApiParameter(
            "type", str, enum=["token", "nft", "dex", "lending", "custom"]
        ),
        OpenApiParameter("creator", str, description="Creator address."),
    ],
    responses={200: _page("V1ContractPage", ContractItem), 400: ErrorBody},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def list_contracts(request):
    """
    List tracked contracts in the cursor-based shape the SDKs expect.

    Query params: ``first`` (default 20, clamped to 0..200), ``after`` /
    ``before`` (opaque cursors), ``search`` (name or contract id, partial),
    ``verified`` (true/false), ``type`` and ``creator``.

    Contracts with no stored type report (and match the filter) ``custom``.
    """
    try:
        first = _parse_first(request.query_params.get("first"))
    except ValueError as exc:
        return Response(
            {"code": "INVALID_ARGUMENT", "message": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    queryset = TrackedContract.objects.all()

    contract_type = request.query_params.get("type")
    if contract_type == "custom":
        queryset = queryset.filter(
            Q(contract_type="custom")
            | Q(contract_type__isnull=True)
            | Q(contract_type="")
        )
    elif contract_type:
        queryset = queryset.filter(contract_type=contract_type)
    creator = request.query_params.get("creator")
    if creator:
        queryset = queryset.filter(creator=creator)

    search = request.query_params.get("search")
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search) | Q(contract_id__icontains=search)
        )

    verified = _bool_param(request.query_params.get("verified"))
    if verified is not None:
        verified_ids = ContractVerification.objects.filter(
            status=ContractVerification.Status.VERIFIED
        ).values("contract_id")
        queryset = (
            queryset.filter(pk__in=verified_ids)
            if verified
            else queryset.exclude(pk__in=verified_ids)
        )

    base = queryset
    total = base.count()

    ordered = base.order_by("-id")
    for name, lookup in (("after", "id__lt"), ("before", "id__gt")):
        raw = request.query_params.get(name)
        if raw is None:
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return Response(
                {"error": f"Invalid {name} cursor"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ordered = ordered.filter(**{lookup: value})

    page = list(ordered[: first + 1])
    contracts = page[:first]
    items = [_contract_to_sdk(c) for c in contracts]
    if contracts:
        has_next = base.filter(id__lt=contracts[-1].id).exists()
        has_previous = base.filter(id__gt=contracts[0].id).exists()
    else:
        has_next = len(page) > first
        has_previous = False

    return Response(
        {
            "items": items,
            "pageInfo": {
                "hasNextPage": has_next,
                "hasPreviousPage": has_previous,
                "startCursor": str(contracts[0].id) if contracts else None,
                "endCursor": str(contracts[-1].id) if contracts else None,
            },
            "totalCount": total,
        }
    )


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------

SUPPORTED_TRIGGERS = {"event.created"}


def _webhook_to_sdk(webhook: WebhookSubscription, *, reveal_secret: bool = False) -> dict:
    if webhook.status == WebhookSubscription.STATUS_SUSPENDED:
        state = "failed"
    elif not webhook.is_active:
        state = "paused"
    else:
        state = "active"
    return {
        "id": str(webhook.id),
        "url": webhook.target_url,
        "triggers": ["event.created"],
        "contractId": webhook.contract.contract_id,
        "status": state,
        # The secret is shown once, when the webhook is created.
        "secret": webhook.secret if reveal_secret else "",
        "createdAt": _isoformat(webhook.created_at),
        "lastDeliveredAt": _isoformat(webhook.last_triggered),
        "failureCount": webhook.failure_count,
    }


def _bad_request(message: str, code: str = "INVALID_ARGUMENT"):
    return Response(
        {"code": code, "message": message}, status=status.HTTP_400_BAD_REQUEST
    )


def _not_found(message: str = "Webhook not found"):
    return Response(
        {"code": "NOT_FOUND", "message": message}, status=status.HTTP_404_NOT_FOUND
    )


def _visible_webhooks(user):
    queryset = WebhookSubscription.objects.select_related("contract")
    return queryset if user.is_staff else queryset.filter(contract__owner=user)


def _validate_triggers(triggers):
    if (
        not isinstance(triggers, list)
        or not triggers
        or not all(isinstance(t, str) for t in triggers)
    ):
        return "triggers must be a non-empty list of strings."
    unsupported = sorted(set(triggers) - SUPPORTED_TRIGGERS)
    if unsupported:
        return (
            f"Unsupported trigger(s): {', '.join(unsupported)}. "
            f"Supported: {', '.join(sorted(SUPPORTED_TRIGGERS))}."
        )
    return None


def _validate_url(url):
    if not isinstance(url, str) or not url:
        return None, "url is required."
    try:
        return check_outbound_url(url), None
    except UnsafeOutboundURL as exc:
        return None, str(exc)


@extend_schema(
    tags=[TAG],
    methods=["GET"],
    summary="List webhooks",
    operation_id="v1_webhooks_list",
    responses={
        200: inline_serializer(
            name="V1WebhookList",
            fields={
                "items": type(WebhookItem)(many=True),
                "totalCount": serializers.IntegerField(),
            },
        )
    },
)
@extend_schema(
    tags=[TAG],
    methods=["POST"],
    summary="Create a webhook",
    request=inline_serializer(
        name="V1WebhookCreate",
        fields={
            "url": serializers.URLField(),
            "triggers": serializers.ListField(child=serializers.CharField()),
            "contractId": serializers.CharField(),
            "secret": serializers.CharField(required=False, max_length=64),
            "eventType": serializers.CharField(required=False),
        },
    ),
    responses={201: WebhookItem, 400: ErrorBody, 404: ErrorBody},
)
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def webhooks_collection(request):
    """List the caller's webhooks, or create one."""
    if request.method == "GET":
        webhooks = list(_visible_webhooks(request.user).order_by("-id"))
        return Response(
            {
                "items": [_webhook_to_sdk(w) for w in webhooks],
                "totalCount": len(webhooks),
            }
        )

    data = request.data if isinstance(request.data, dict) else {}
    url, error = _validate_url(data.get("url"))
    if error:
        return _bad_request(error)
    error = _validate_triggers(data.get("triggers"))
    if error:
        return _bad_request(error)

    contract_id = data.get("contractId")
    if not contract_id:
        return _bad_request(
            "contractId is required: webhooks are scoped to one tracked contract."
        )
    contract_qs = TrackedContract.objects.filter(contract_id=contract_id)
    if not request.user.is_staff:
        contract_qs = contract_qs.filter(owner=request.user)
    contract = contract_qs.first()
    if contract is None:
        return _not_found("Contract not found")

    secret = data.get("secret") or ""
    if not isinstance(secret, str) or len(secret) > 64:
        return _bad_request("secret must be a string of at most 64 characters.")

    webhook = WebhookSubscription.objects.create(
        contract=contract,
        target_url=url,
        event_type=str(data.get("eventType") or ""),
        secret=secret,
    )
    return Response(
        _webhook_to_sdk(webhook, reveal_secret=True), status=status.HTTP_201_CREATED
    )


_WEBHOOK_ID = OpenApiParameter("webhook_id", str, OpenApiParameter.PATH)


@extend_schema(
    tags=[TAG], methods=["GET"], summary="Get a webhook", operation_id="v1_webhooks_get",
    parameters=[_WEBHOOK_ID], responses={200: WebhookItem, 404: ErrorBody},
)
@extend_schema(
    tags=[TAG], methods=["PATCH"], summary="Update a webhook",
    parameters=[_WEBHOOK_ID],
    request=inline_serializer(
        name="V1WebhookUpdate",
        fields={
            "url": serializers.URLField(required=False),
            "triggers": serializers.ListField(child=serializers.CharField(), required=False),
            "status": serializers.ChoiceField(choices=["active", "paused"], required=False),
        },
    ),
    responses={200: WebhookItem, 400: ErrorBody, 404: ErrorBody},
)
@extend_schema(
    tags=[TAG], methods=["DELETE"], summary="Delete a webhook",
    parameters=[_WEBHOOK_ID], responses={204: None, 404: ErrorBody},
)
@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def webhook_detail(request, webhook_id: str):
    """Read, update or delete one of the caller's webhooks."""
    if not str(webhook_id).isdigit():
        return _not_found()
    webhook = _visible_webhooks(request.user).filter(pk=int(webhook_id)).first()
    if webhook is None:
        return _not_found()

    if request.method == "GET":
        return Response(_webhook_to_sdk(webhook))

    if request.method == "DELETE":
        webhook.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    data = request.data if isinstance(request.data, dict) else {}
    update_fields = []
    if "url" in data:
        url, error = _validate_url(data.get("url"))
        if error:
            return _bad_request(error)
        webhook.target_url = url
        update_fields.append("target_url")
    if "triggers" in data:
        error = _validate_triggers(data.get("triggers"))
        if error:
            return _bad_request(error)
    if "status" in data:
        wanted = data.get("status")
        if wanted not in {"active", "paused"}:
            return _bad_request("status must be 'active' or 'paused'.")
        webhook.is_active = wanted == "active"
        update_fields.append("is_active")
        if wanted == "active":
            webhook.status = WebhookSubscription.STATUS_ACTIVE
            update_fields.append("status")
    if update_fields:
        webhook.save(update_fields=update_fields)
    return Response(_webhook_to_sdk(webhook))


@extend_schema(
    tags=[TAG],
    summary="Send a signed test delivery to a webhook",
    parameters=[_WEBHOOK_ID],
    request=None,
    responses={
        200: inline_serializer(
            name="V1WebhookTestResponse", fields={"status": serializers.CharField()}
        ),
        400: ErrorBody,
        404: ErrorBody,
    },
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def webhook_test(request, webhook_id: str):
    """Send a signed test payload to one of the caller's webhooks."""
    if not str(webhook_id).isdigit():
        return _not_found()
    webhook = _visible_webhooks(request.user).filter(pk=int(webhook_id)).first()
    if webhook is None:
        return _not_found()
    _, error = _validate_url(webhook.target_url)
    if error:
        return _bad_request(error)
    send_test_webhook(webhook)
    return Response({"status": "test_webhook_queued"})


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------


@extend_schema(
    tags=[TAG],
    summary="Get a transaction",
    parameters=[OpenApiParameter("tx_hash", str, OpenApiParameter.PATH)],
    responses={200: TransactionItem, 404: ErrorBody},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def get_transaction(request, tx_hash: str):
    """
    Return a transaction reconstructed from its indexed events.

    The backend stores no XDR, fee, source account or operation count, so those
    fields are empty strings / ``0``. ``status`` is ``success`` because only
    events of successful contract calls are indexed.
    """
    events = list(
        ContractEvent.objects.select_related("contract")
        .filter(tx_hash=tx_hash)
        .order_by("ledger", "event_index", "id")
    )
    if not events:
        return Response(
            {"code": "NOT_FOUND", "message": "Transaction not found"},
            status=status.HTTP_404_NOT_FOUND,
        )
    contract_ids = []
    for event in events:
        if event.contract.contract_id not in contract_ids:
            contract_ids.append(event.contract.contract_id)
    return Response(
        {
            "hash": tx_hash,
            "ledger": events[0].ledger,
            "createdAt": _isoformat(events[0].timestamp),
            "sourceAccount": "",
            "fee": "",
            "status": "success",
            "operationCount": 0,
            "envelopeXdr": "",
            "resultXdr": "",
            "metaXdr": "",
            "contractIds": contract_ids,
        }
    )


# ---------------------------------------------------------------------------
# On-chain indexer statistics, batch recording, and contract status
# ---------------------------------------------------------------------------

IndexerStatsItem = inline_serializer(
    name="V1IndexerStats",
    fields={
        "indexer": serializers.CharField(),
        "eventsRecorded": serializers.IntegerField(),
    },
)
ContractStatusItem = inline_serializer(
    name="V1ContractStatus",
    fields={
        "paused": serializers.BooleanField(),
        "admin": serializers.CharField(allow_null=True),
        "totalEvents": serializers.IntegerField(),
    },
)
BatchEventEntryInput = inline_serializer(
    name="V1EventEntryInput",
    fields={
        "contractId": serializers.CharField(max_length=56),
        "eventType": serializers.CharField(max_length=100),
        "payloadHash": serializers.CharField(max_length=64),
    },
)
RecordEventsBatchInput = inline_serializer(
    name="V1RecordEventsBatchInput",
    fields={
        "events": serializers.ListField(
            child=BatchEventEntryInput, min_length=1, max_length=25
        ),
    },
)
RecordEventsBatchOutput = inline_serializer(
    name="V1RecordEventsBatchResponse",
    fields={
        "status": serializers.CharField(),
        "totalEvents": serializers.IntegerField(allow_null=True),
        "txHash": serializers.CharField(allow_null=True),
        "transactionStatus": serializers.CharField(allow_null=True),
        "error": serializers.CharField(allow_null=True),
    },
)


@extend_schema(
    tags=[TAG],
    summary="Get event recording statistics for an indexer (SC-13)",
    parameters=[OpenApiParameter("address", str, OpenApiParameter.PATH)],
    responses={200: IndexerStatsItem, 400: ErrorBody, 401: ErrorBody},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_indexer_stats(request, address: str):
    """Return the number of events recorded on-chain by ``address``."""
    if not _is_valid_account_address(address):
        return _bad_request(
            "Must be a valid Stellar account address (G..., 56 characters)."
        )

    success, value = SorobanClient().get_indexer_stats(address)
    if not success:
        return _bad_request(str(value), code="CONTRACT_READ_FAILED")

    return Response({"indexer": address, "eventsRecorded": int(value)})


@extend_schema(
    tags=[TAG],
    summary="Record a batch of 1 to 25 events on-chain (SC-29)",
    request=RecordEventsBatchInput,
    responses={
        202: RecordEventsBatchOutput,
        400: RecordEventsBatchOutput,
        401: ErrorBody,
        429: ErrorBody,
        500: ErrorBody,
    },
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([IngestRateThrottle, AnonRateThrottle, UserRateThrottle])
def record_events_batch(request):
    """Record 1 to 25 events in a single SoroScan contract transaction."""
    raw_body = request.data if isinstance(request.data, dict) else {}
    raw_events = raw_body.get("events")
    if not isinstance(raw_events, list):
        return _bad_request("events must be a list of 1 to 25 event objects.")

    normalized_events = []
    for index, item in enumerate(raw_events):
        if not isinstance(item, dict):
            return _bad_request(f"events[{index}] must be an object.")
        normalized_events.append(
            {
                "contract_id": item.get("contractId"),
                "event_type": item.get("eventType"),
                "payload_hash": item.get("payloadHash"),
            }
        )

    serializer = RecordEventsBatchRequestSerializer(
        data={"events": normalized_events}
    )
    if not serializer.is_valid():
        return _bad_request(
            str(serializer.errors),
            code="INVALID_ARGUMENT",
        )

    entries = serializer.validated_data["events"]

    try:
        with tracer.start_as_current_span(
            "event.record_batch",
            attributes={"batch_size": len(entries)},
        ):
            result = SorobanClient().record_events_batch(entries)

        if result.success:
            return Response(
                {
                    "status": "submitted",
                    "totalEvents": decode_total_events_from_result_xdr(
                        result.result_xdr
                    ),
                    "txHash": result.tx_hash,
                    "transactionStatus": result.status,
                    "error": None,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        return Response(
            {
                "status": "failed",
                "totalEvents": None,
                "txHash": result.tx_hash,
                "transactionStatus": result.status,
                "error": result.error,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )
    except Exception as exc:
        logger.exception("Failed to record batch of %d events", len(entries))
        return Response(
            {"code": "INTERNAL_ERROR", "message": str(exc)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@extend_schema(
    tags=[TAG],
    summary="Get SoroScan core contract status (SC-28)",
    responses={200: ContractStatusItem, 400: ErrorBody, 401: ErrorBody},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_contract_status(request):
    """Return the on-chain pause state, admin address, and total events."""
    success, value = SorobanClient().get_contract_status()
    if not success:
        return _bad_request(str(value), code="CONTRACT_READ_FAILED")

    return Response(
        {
            "paused": bool(value["paused"]),
            "admin": value["admin"],
            "totalEvents": int(value["total_events"]),
        }
    )
