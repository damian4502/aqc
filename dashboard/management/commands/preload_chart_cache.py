"""Keep the chart bin cache warm for the last N days.

Run once:

    python manage.py preload_chart_cache --once

Or leave it running (the cache-preload container does this):

    python manage.py preload_chart_cache

Environment (defaults in parentheses):

    CHART_CACHE_PRELOAD_DAYS       history to warm (7)
    CHART_CACHE_PRELOAD_EVERY      seconds between passes (300)
    CHART_CACHE_PRELOAD_INTERVALS  comma-separated bin sizes (1,5,15,60,1440,0)
    CHART_CACHE_PRELOAD_BATCH      room/parameter pairs per load (8)
"""

import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from dashboard.cache_preload import (
    parse_batch,
    parse_days,
    parse_every,
    parse_intervals,
    preload_chart_cache,
)


class Command(BaseCommand):
    help = "Fill chart hour and day cache sections for the recent window."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="How many days back to warm. Defaults to CHART_CACHE_PRELOAD_DAYS (7).",
        )
        parser.add_argument(
            "--every",
            type=int,
            default=None,
            help="Seconds between passes. Defaults to CHART_CACHE_PRELOAD_EVERY (300).",
        )
        parser.add_argument(
            "--intervals",
            default=None,
            help="Comma-separated bin sizes, including 0 for all recorded values.",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Warm the window once and exit.",
        )

    def handle(self, *args, **options):
        import logging

        log = logging.getLogger("aqc.chart")
        days = parse_days(
            settings.CHART_CACHE_PRELOAD_DAYS if options["days"] is None else options["days"]
        )
        every = parse_every(
            settings.CHART_CACHE_PRELOAD_EVERY if options["every"] is None else options["every"]
        )
        intervals = parse_intervals(
            settings.CHART_CACHE_PRELOAD_INTERVALS
            if options["intervals"] is None
            else options["intervals"]
        )
        batch = parse_batch(settings.CHART_CACHE_PRELOAD_BATCH)
        once = options["once"]
        log.info(
            "chart preload config days=%s every=%ss batch=%s intervals=%s",
            days,
            every,
            batch,
            ",".join(str(item) for item in intervals),
        )
        while True:
            close_old_connections()
            try:
                preload_chart_cache(days=days, intervals=intervals, batch_size=batch)
            except Exception:
                log.exception("chart preload failed")
            if once:
                return
            log.info("chart preload sleeping %ss", every)
            time.sleep(every)
