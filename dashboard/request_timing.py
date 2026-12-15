"""Time every Django view the same way chart stages are timed.

The line is only the request total until a view marks a part:

    from dashboard.request_timing import tick

    with tick("events"):
        ...

Each line also carries the SQL calls made during the request: ``sql`` is the
count, ``sql_ms`` their total time, and ``slow_sql`` the slowest one. The
slowest statement is printed on the next line. Set ``REQUEST_LOG_ALL_SQL``
to also print every statement.
"""

import logging
import time
from contextvars import ContextVar

from dashboard.bin_cache import ChartSpan

_current = ContextVar("aqc_request_span", default=None)
_log = logging.getLogger("aqc.chart")
_SQL_LIMIT = 2000
_PARAMS_LIMIT = 240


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


def _log_all_sql():
    try:
        from django.conf import settings
        return bool(getattr(settings, "REQUEST_LOG_ALL_SQL", False))
    except Exception:
        return False


def _sql_text(sql, params):
    text = " ".join(str(sql).split())
    if params not in (None, [], ()):
        rendered = " ".join(repr(params).split())
        if len(rendered) > _PARAMS_LIMIT:
            rendered = rendered[: _PARAMS_LIMIT - 3] + "..."
        text = f"{text} | {rendered}"
    if len(text) > _SQL_LIMIT:
        text = text[: _SQL_LIMIT - 3] + "..."
    return text


class _SqlCounter:
    """Count and time cursor executions. One wrapper is shared by every database."""

    def __init__(self, keep_all=False):
        self.keep_all = keep_all
        self.count = 0
        self.seconds = 0.0
        self.slowest = 0.0
        self.slowest_sql = ""
        self.calls = []

    def __call__(self, execute, sql, params, many, context):
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            elapsed = time.perf_counter() - started
            text = _sql_text(sql, params)
            self.count += 1
            self.seconds += elapsed
            if elapsed > self.slowest or not self.slowest_sql:
                self.slowest = elapsed
                self.slowest_sql = text
            if self.keep_all:
                self.calls.append((elapsed, text))


def _attach_sql():
    """Wrap every configured database. Returns ``(counter, contexts)``."""
    try:
        from django.db import connections
        aliases = list(connections)
    except Exception:
        return None, []
    counter = _SqlCounter(keep_all=_log_all_sql())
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


def _emit_sql(span, counter):
    if counter is None or not counter.count or not counter.slowest_sql:
        return
    for elapsed, text in counter.calls:
        _log.info("%s %s sql %.1fms %s", span.prefix, span.kind, elapsed * 1000, text)
    _log.info(
        "%s %s slow_sql %.1fms %s",
        span.prefix,
        span.kind,
        counter.slowest * 1000,
        counter.slowest_sql,
    )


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
            _emit_sql(span, counter)
            _current.reset(token)
