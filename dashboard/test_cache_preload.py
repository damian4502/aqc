"""Chart cache preload walks every measured pair for the configured window."""

import unittest
from datetime import datetime, timedelta, timezone

from dashboard.cache_preload import (
    parse_batch,
    parse_days,
    parse_every,
    parse_intervals,
    preload_chart_cache,
)


class ParseTests(unittest.TestCase):
    def test_days_default_and_reject_junk(self):
        self.assertEqual(parse_days(None), 7)
        self.assertEqual(parse_days("14"), 14)
        self.assertEqual(parse_days("0"), 7)
        self.assertEqual(parse_days("nope"), 7)

    def test_every_stays_at_least_30_seconds(self):
        self.assertEqual(parse_every(None), 300)
        self.assertEqual(parse_every("60"), 60)
        self.assertEqual(parse_every("5"), 300)

    def test_intervals_keep_known_sizes_and_raw(self):
        self.assertEqual(parse_intervals(""), (1, 5, 15, 60, 1440, 0))
        self.assertEqual(parse_intervals("0,1,99,15"), (0, 1, 15))
        self.assertEqual(parse_intervals("nope"), (1, 5, 15, 60, 1440, 0))


class PreloadTests(unittest.TestCase):
    def test_warms_each_interval_for_the_requested_days(self):
        now = datetime(2026, 6, 8, 12, 0, tzinfo=timezone.utc)
        calls = []

        def load(pairs, start, end, interval, now=None):
            calls.append((list(pairs), start, end, interval, now))

        def pairs_for(start, end):
            return [(1, 5), (1, 5), (None, 2), (2, 9)]

        with self.assertLogs("aqc.chart", level="INFO") as caught:
            summary = preload_chart_cache(
                days=7,
                intervals="1,60",
                batch_size=8,
                now=now,
                load=load,
                pairs_for=pairs_for,
            )

        self.assertEqual(summary["pairs"], 2)
        self.assertEqual(summary["start"], now - timedelta(days=7))
        self.assertEqual([call[3] for call in calls], [1, 60])
        self.assertEqual(calls[0][0], [(1, 5), (2, 9)])
        self.assertEqual(calls[0][1], now - timedelta(days=7))
        self.assertEqual(calls[0][2], now)
        self.assertIn("chart preload days=7 pairs=2", "\n".join(caught.output))

    def test_batches_pairs(self):
        calls = []
        preload_chart_cache(
            days=3,
            intervals=(60,),
            batch_size=2,
            now=datetime(2026, 6, 8, tzinfo=timezone.utc),
            load=lambda pairs, start, end, interval, now=None: calls.append(list(pairs)),
            pairs_for=lambda start, end: [(1, 1), (1, 2), (1, 3)],
        )
        self.assertEqual(calls, [[(1, 1), (1, 2)], [(1, 3)]])

    def test_empty_window_does_not_load(self):
        calls = []
        summary = preload_chart_cache(
            days=7,
            now=datetime(2026, 6, 8, tzinfo=timezone.utc),
            load=lambda *args, **kwargs: calls.append(args),
            pairs_for=lambda start, end: [],
        )
        self.assertEqual(calls, [])
        self.assertEqual(summary["pairs"], 0)

    def test_batch_parser(self):
        self.assertEqual(parse_batch("4"), 4)
        self.assertEqual(parse_batch("0"), 8)
