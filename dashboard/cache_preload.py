"""Warm the chart bin cache for a recent window.

Charts read hour packs and day sections. This walk calls the same loader a
chart uses, so the first real request finds those sections already stored.
The open hour stays short-lived; later passes refresh it and any hour that
a new measurement invalidated.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta

from dashboard.bin_cache import KNOWN_INTERVALS

_log = logging.getLogger("aqc.chart")

DEFAULT_DAYS = 7
DEFAULT_EVERY_SECONDS = 300
DEFAULT_BATCH = 8
# One-minute charts are the default view, so they are warmed first.
# Interval 0 stores every recorded value and is the heaviest pass.
DEFAULT_INTERVALS = (1, 5, 15, 60, 1440, 0)


def parse_days(value, default=DEFAULT_DAYS):
    """Days of history to warm. At least one day."""
    try:
        days = int(value)
    except (TypeError, ValueError):
        return default
    if days < 1:
        return default
    return days


def parse_every(value, default=DEFAULT_EVERY_SECONDS):
    """Seconds between passes. Never faster than 30s, so a loop cannot spin."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return default
    if seconds < 30:
        return default
    return seconds


def parse_batch(value, default=DEFAULT_BATCH):
    try:
        size = int(value)
    except (TypeError, ValueError):
        return default
    if size < 1:
        return default
    return size


def parse_intervals(value, default=DEFAULT_INTERVALS):
    """Comma-separated chart intervals. Unknown sizes are dropped."""
    if value is None or value == "":
        return tuple(default)
    if isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        parts = str(value).split(",")
    allowed = set(KNOWN_INTERVALS) | {0}
    found = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        try:
            interval = int(part)
        except ValueError:
            continue
        if interval in allowed and interval not in found:
            found.append(interval)
    return tuple(found) if found else tuple(default)


def _chunks(items, size):
    items = list(items)
    for offset in range(0, len(items), size):
        yield items[offset:offset + size]


def preload_chart_cache(
    days=DEFAULT_DAYS,
    intervals=DEFAULT_INTERVALS,
    batch_size=DEFAULT_BATCH,
    now=None,
    load=None,
    pairs_for=None,
):
    """Fill hour and day sections for every measured pair in the window.

    Returns a small summary dict. ``load`` and ``pairs_for`` are injectable
    so the walk can be tested without a database.
    """
    if load is None:
        from dashboard.bin_cache import load_binned_pairs

        load = load_binned_pairs
    if pairs_for is None:
        from dashboard.bin_cache import distinct_measurement_pairs

        pairs_for = distinct_measurement_pairs
    days = parse_days(days)
    intervals = parse_intervals(intervals)
    batch_size = parse_batch(batch_size)
    if now is None:
        from django.utils import timezone

        moment = timezone.now()
    else:
        moment = now
    start = moment - timedelta(days=days)
    raw_pairs = pairs_for(start, moment) or []
    pairs = []
    seen = set()
    for room_id, parameter_id in raw_pairs:
        if room_id is None or parameter_id is None:
            continue
        key = (int(room_id), int(parameter_id))
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)

    started = time.perf_counter()
    timings = []
    if pairs:
        for interval in intervals:
            tick = time.perf_counter()
            for chunk in _chunks(pairs, batch_size):
                load(chunk, start, moment, interval, now=moment)
            timings.append((interval, (time.perf_counter() - tick) * 1000))

    total = (time.perf_counter() - started) * 1000
    parts = " ".join(f"{interval}={ms:.0f}ms" for interval, ms in timings)
    _log.info(
        "chart preload days=%s pairs=%s batches=%s total=%.0fms %s",
        days,
        len(pairs),
        (len(pairs) + batch_size - 1) // batch_size if pairs else 0,
        total,
        parts,
    )
    return {
        "days": days,
        "pairs": len(pairs),
        "intervals": timings,
        "start": start,
        "end": moment,
    }
