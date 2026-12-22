"""Partial tests for ResponseTimeMiddleware / X-Response-Time (issue #2143).

This file is the first (~10%) slice of the issue: presence and documented
format of the header. Remaining follow-up cases: header absent when
``process_request`` never ran, and an endpoint-level assertion through the
Django test client (plus the documented decision on non-API paths — the
middleware does not path-filter today, so admin/static responses also carry it).
"""
import re

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from soroscan.middleware import ResponseTimeMiddleware

_HEADER = "X-Response-Time"
_FORMAT = re.compile(r"^\d+\.\d{3}$")


@pytest.fixture
def rf():
    return RequestFactory()


class TestResponseTimeMiddleware:
    def test_header_present_and_matches_documented_format(self, rf):
        request = rf.get("/api/events/")
        middleware = ResponseTimeMiddleware(lambda req: HttpResponse("OK"))

        response = middleware(request)

        assert _FORMAT.fullmatch(response[_HEADER])
        assert float(response[_HEADER]) >= 0
