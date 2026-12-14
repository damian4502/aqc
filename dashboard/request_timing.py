"""Time every Django view the same way chart stages are timed.

The line is only the request total until a view marks a part:

    from dashboard.request_timing import tick

    with tick("events"):
        ...

Each line also carries the SQL calls made during the request: ``sql`` is the
count, ``sql_ms`` their total time, and ``slow_sql`` the slowest one.
"""

import time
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


class _SqlCounter:
    """Count and time cursor executions. One wrapper is shared by every database."""

    def __init__(self):
        self.count = 0
        self.seconds = 0.0
        self.slowest = 0.0

    def __call__(self, execute, sql, params, many, context):
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            elapsed = time.perf_counter() - started
            self.count += 1
            self.seconds += elapsed
            if elapsed > self.slowest:
                self.slowest = elapsed


def _attach_sql():
    """Wrap every configured database. Returns ``(counter, contexts)``."""
    try:
        from django.db import connections
        aliases = list(connections)
    except Exception:
        return None, []
    counter = _SqlCounter()
    entered = []
    for alias in aliases:
        try:
            ctx = connections[alias].execute_wrapper(counter)
            ctx.__enter__()
        except Exception:
            continue
        entered.append(ctx)
    return counter, entered


def _detach_sql(entered):
    for ctx in reversed(entered):
        try:
            ctx.__exit__(None, None, None)
        except Exception:
            continue


def _note_sql(span, counter):
    if counter is None:
        return
    span.meta["sql"] = counter.count
    span.meta["sql_ms"] = f"{counter.seconds * 1000:.1f}"
    if counter.count:
        span.meta["slow_sql"] = f"{counter.slowest * 1000:.1f}"


class RequestTimingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        span = ChartSpan("-", prefix="request")
        request.span = span
        token = _current.set(span)
        counter, wrappers = _attach_sql()
        status = "error"
        try:
            response = self.get_response(request)
            status = getattr(response, "status_code", "-")
            return response
        finally:
            _detach_sql(wrappers)
            _note_sql(span, counter)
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
