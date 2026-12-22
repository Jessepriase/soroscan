from django.urls import path, re_path

from . import views

urlpatterns = [
    path("events", views.list_events, name="v1-events"),
    path("events/by-contracts", views.events_by_contracts, name="v1-events-by-contracts"),
    path("contracts", views.list_contracts, name="v1-contracts"),
    path("contracts/<str:contract_id>", views.get_contract, name="v1-contract-detail"),
    path(
        "contracts/<str:contract_id>/events",
        views.list_contract_events,
        name="v1-contract-events",
    ),
    path(
        "contracts/<str:contract_id>/health",
        views.get_contract_health,
        name="v1-contract-health",
    ),
    path("webhooks", views.webhooks_collection, name="v1-webhooks"),
    path("webhooks/<str:webhook_id>", views.webhook_detail, name="v1-webhook-detail"),
    path("webhooks/<str:webhook_id>/test", views.webhook_test, name="v1-webhook-test"),
    path("transactions/<str:tx_hash>", views.get_transaction, name="v1-transaction-detail"),
    path("indexer-stats/<str:address>", views.get_indexer_stats, name="v1-indexer-stats"),
    path("record-events-batch", views.record_events_batch, name="v1-record-events-batch"),
    path("contract-status", views.get_contract_status, name="v1-contract-status"),
    path("webhooks/dead-letters/bulk-replay", views.bulk_replay_dead_letters, name="v1-webhook-bulk-replay"),
    # Issue #1406: batch replay of dead-lettered deliveries. The trailing
    # slash is optional so both `/webhooks/dlq/replay` and
    # `/webhooks/dlq/replay/` resolve without an APPEND_SLASH redirect
    # (which would drop the POST body).
    re_path(
        r"^webhooks/dlq/replay/?$",
        views.replay_dlq_webhooks,
        name="v1-webhook-dlq-replay",
    ),
]
