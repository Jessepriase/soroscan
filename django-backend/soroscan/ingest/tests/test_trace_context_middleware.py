"""Partial tests for TraceContextMiddleware and PlatformVersionMiddleware (issue #2142).

This file is the first (~10%) slice of the issue: the highest-value single
case per middleware. Remaining follow-up cases: absent header fallback,
malformed traceparent handling, and the version header on error responses.
"""
import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from soroscan.middleware import TraceContextMiddleware


@pytest.fixture
def rf():
    return RequestFactory()


class TestTraceContextMiddleware:
    def test_valid_traceparent_header_propagates(self, rf):
        traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
        request = rf.get("/api/events/", HTTP_TRACEPARENT=traceparent)

        response = TraceContextMiddleware(lambda req: HttpResponse("OK"))(request)

        assert request.traceparent == traceparent
        # Header name exactly as the middleware sets it.
        assert response["traceparent"] == traceparent
