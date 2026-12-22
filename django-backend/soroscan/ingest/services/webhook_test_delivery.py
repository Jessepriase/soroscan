"""Signed test delivery shared by the /api/ingest and /v1 webhook test routes."""
import hashlib
import hmac
import json
import logging

import requests as http_requests
from django.utils import timezone

from soroscan.ingest.models import WebhookSubscription
from soroscan.ingest.url_safety import check_outbound_url
from soroscan.webhook_signing import build_x_signature_header

logger = logging.getLogger(__name__)


def send_test_webhook(webhook: WebhookSubscription) -> None:
    """POST a signed test payload to ``webhook`` (no redirects, SSRF-checked)."""
    test_payload = {
        "event_type": "test",
        "payload": {"message": "This is a test webhook"},
        "contract_id": webhook.contract.contract_id,
        "timestamp": timezone.now().isoformat(),
    }
    payload_bytes = json.dumps(test_payload, sort_keys=True).encode("utf-8")
    algorithm = (webhook.signature_algorithm or WebhookSubscription.SIGNATURE_SHA256).lower()
    if algorithm == WebhookSubscription.SIGNATURE_SHA1:
        digestmod, prefix = hashlib.sha1, "sha1"
    else:
        digestmod, prefix = hashlib.sha256, "sha256"
    sig_hex = hmac.new(
        webhook.secret.encode("utf-8"), msg=payload_bytes, digestmod=digestmod
    ).hexdigest()

    headers = {
        "Content-Type": "application/json",
        "X-SoroScan-Signature": f"{prefix}={sig_hex}",
        "X-SoroScan-Timestamp": timezone.now().isoformat(),
    }
    try:
        headers["X-Signature"] = build_x_signature_header(payload_bytes)
    except ValueError:
        pass

    try:
        check_outbound_url(webhook.target_url)
        http_requests.post(
            webhook.target_url,
            data=payload_bytes,
            headers=headers,
            timeout=10,
            allow_redirects=False,
        )
    except http_requests.RequestException as exc:
        logger.warning(
            "Test webhook delivery to %s failed: %s",
            webhook.target_url,
            exc,
            extra={"webhook_id": webhook.id},
        )
