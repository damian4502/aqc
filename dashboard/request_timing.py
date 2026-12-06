"""Time every Django view the same way chart stages are timed.

The line is only the request total until a view marks a part:

    from dashboard.request_timing import tick

    with tick("events"):
        ...
"""

from contextvars import ContextVar

from dashboard.bin_cache import ChartSpan

_current = ContextVar("aqc_request_span", default=None)


class _NullTick:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def tick(name):
    """Time one block of the current request. Does nothing outside a request."""
    span = _current.get()
    if span is None:
        return _NullTick()
    return span.time(name)


def current_span():
    return _current.get()


class RequestTimingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        span = ChartSpan("-", prefix="request")
        request.span = span
        token = _current.set(span)
        status = "error"
        try:
            response = self.get_response(request)
            status = getattr(response, "status_code", "-")
            return response
        finally:
            match = getattr(request, "resolver_match", None)
            if match is not None:
                span.kind = match.url_name or match.view_name or request.path
                if match.view_name and match.view_name != span.kind:
                    span.meta["view"] = match.view_name
            else:
                span.kind = getattr(request, "path", "-") or "-"
            span.meta["status"] = status
            span.emit(always=True)
            _current.reset(token)
