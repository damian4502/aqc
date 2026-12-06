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


if __name__ == "__main__":
    unittest.main()
