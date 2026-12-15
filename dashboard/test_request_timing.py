"""Request timing logs a total and any blocks a view marks with tick()."""

import time
import unittest
from types import SimpleNamespace

from dashboard.bin_cache import ChartSpan
from dashboard.request_timing import RequestTimingMiddleware, current_span, tick


class RequestTimingTests(unittest.TestCase):
    def test_view_logs_only_the_total(self):
        request = SimpleNamespace(path="/compare/", method="GET")

        def view(req):
            self.assertIs(current_span(), req.span)
            return SimpleNamespace(status_code=200)

        request.resolver_match = SimpleNamespace(url_name="compare", view_name="dashboard:compare")
        with self.assertLogs("aqc.chart", level="INFO") as caught:
            response = RequestTimingMiddleware(view)(request)
        self.assertEqual(response.status_code, 200)
        line = "\n".join(caught.output)
        self.assertIn("request compare total=", line)
        self.assertIn("status=200", line)
        self.assertIn("view=dashboard:compare", line)
        self.assertNotIn("slowest=", line)

    def test_tick_is_a_named_part(self):
        request = SimpleNamespace(
            path="/room/1/",
            method="GET",
            resolver_match=SimpleNamespace(url_name="room_detail", view_name="room_detail"),
        )

        def view(req):
            with tick("events"):
                time.sleep(0.002)
            return SimpleNamespace(status_code=200)

        with self.assertLogs("aqc.chart", level="INFO") as caught:
            RequestTimingMiddleware(view)(request)
        line = "\n".join(caught.output)
        self.assertIn("slowest=", line)
        self.assertIn("events=", line)

    def test_tick_outside_a_request_does_nothing(self):
        self.assertIsNone(current_span())
        with tick("events"):
            pass

    def test_failed_view_still_logs(self):
        request = SimpleNamespace(
            path="/missing",
            method="GET",
            resolver_match=None,
        )

        def view(req):
            raise RuntimeError("boom")

        with self.assertLogs("aqc.chart", level="INFO") as caught:
            with self.assertRaises(RuntimeError):
                RequestTimingMiddleware(view)(request)
        line = "\n".join(caught.output)
        self.assertIn("request /missing total=", line)
        self.assertIn("status=error", line)

    def test_chart_line_keeps_its_shape(self):
        clock = ChartSpan("bins")
        clock.add("plan", time.perf_counter())
        clock.meta["pairs"] = 1
        with self.assertLogs("aqc.chart", level="INFO") as caught:
            clock.emit()
        line = caught.output[0]
        self.assertIn("chart bins total=", line)
        self.assertIn("slowest=plan", line)
        self.assertIn("pairs=1", line)

    def test_sql_counter_records_each_call(self):
        from dashboard.request_timing import _SqlCounter, _note_sql

        counter = _SqlCounter()

        def execute(sql, params, many, context):
            time.sleep(0.002)
            return "ok"

        def faster(sql, params, many, context):
            return "ok"

        self.assertEqual(counter(execute, "SELECT slow", None, False, None), "ok")
        self.assertEqual(counter(faster, "  SELECT   fast  ", (1,), False, None), "ok")
        span = ChartSpan("compare", prefix="request")
        _note_sql(span, counter)
        self.assertEqual(span.meta["sql"], 2)
        self.assertGreater(float(span.meta["sql_ms"]), 1.0)
        self.assertGreater(float(span.meta["slow_sql"]), 1.0)
        self.assertEqual(counter.slowest_sql, "SELECT slow")

        failed = _SqlCounter()

        def boom(sql, params, many, context):
            raise RuntimeError("sql")

        with self.assertRaises(RuntimeError):
            failed(boom, "SELECT 1", None, False, None)
        self.assertEqual(failed.count, 1)

    def test_request_log_counts_database_calls(self):
        from django.conf import settings
        from django.db import connection

        engine = settings.DATABASES.get("default", {}).get("ENGINE", "")
        if "sqlite" not in engine:
            self.skipTest("sqlite only")
        request = SimpleNamespace(
            path="/compare/",
            method="GET",
            resolver_match=SimpleNamespace(url_name="compare", view_name="compare"),
        )

        def view(req):
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            return SimpleNamespace(status_code=200)

        with self.assertLogs("aqc.chart", level="INFO") as caught:
            RequestTimingMiddleware(view)(request)
        line = "\n".join(caught.output)
        self.assertIn("sql=1", line)
        self.assertIn("sql_ms=", line)
        self.assertIn("slow_sql=", line)
        self.assertIn("slow_sql ", line)
        self.assertIn("SELECT 1", line)

    def test_request_log_can_print_every_sql_call(self):
        from django.conf import settings
        from django.db import connection

        engine = settings.DATABASES.get("default", {}).get("ENGINE", "")
        if "sqlite" not in engine:
            self.skipTest("sqlite only")
        request = SimpleNamespace(
            path="/compare/",
            method="GET",
            resolver_match=SimpleNamespace(url_name="compare", view_name="compare"),
        )

        def view(req):
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.execute("SELECT 2")
            return SimpleNamespace(status_code=200)

        previous = getattr(settings, "REQUEST_LOG_ALL_SQL", False)
        settings.REQUEST_LOG_ALL_SQL = True
        try:
            with self.assertLogs("aqc.chart", level="INFO") as caught:
                RequestTimingMiddleware(view)(request)
        finally:
            settings.REQUEST_LOG_ALL_SQL = previous
        line = "\n".join(caught.output)
        self.assertIn("sql ", line)
        self.assertIn("SELECT 1", line)
        self.assertIn("SELECT 2", line)
        self.assertIn("slow_sql ", line)


if __name__ == "__main__":
    unittest.main()
