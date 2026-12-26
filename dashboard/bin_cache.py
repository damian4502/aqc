"""Per-bin means for chart resampling, with hour and day sections above them.

Ranges are minute-precise and almost never repeat, so a cache entry for a whole
From/To window would miss every time. Closed resample bins are reused instead.
Sub-hour bins are packed into the clock hour. A request longer than a day of
those hours is read back as one entry per calendar day: a 10:00–15:00 window
is five hour entries, and 30 days at a 1-minute resample is 30 day entries.
The value is the sum and count of recorded points. Spike removal, ceiling, and
gap fill depend on the requested window, so they run after the bins are assembled.

A bin clipped by the request, and the bin that contains "now", is not taken
from that full-bin cache: it would include points outside the request or miss
samples that just arrived. Closed packs live for 7 days. The pack that contains
now expires in 30 seconds, and a Measurement write drops the packs it touches.
Raw hour packs expire after 24 hours. By then a closed day section already
holds them, so keeping the hours for a week only duplicates the same points.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

_chart_log = logging.getLogger("aqc.chart")

LOCAL_TZ = "Europe/Ljubljana"
CLOSED_TTL = 7 * 24 * 60 * 60
OPEN_TTL = 1
# Interval 0 hours are folded into a day section. They do not need the
# week-long pack lifetime once that day has closed.
RAW_HOUR_TTL = 24 * 60 * 60
KNOWN_INTERVALS = (1, 5, 15, 60, 1440)
# More than one day of hour packs is read as day sections instead.
DAY_SECTION_PACKS = 24
_GET_CHUNK = 200


class ChartSpan:
    """Wall time of one chart stage, logged as a single line."""

    def __init__(self, kind, prefix="chart"):
        self.kind = kind
        self.prefix = prefix
        self.started = time.perf_counter()
        self.parts = {}
        self.meta = {}
        self.pair_list = ()

    def add(self, name, started):
        elapsed = (time.perf_counter() - started) * 1000
        self.parts[name] = self.parts.get(name, 0.0) + elapsed

    def time(self, name):
        return _ChartTick(self, name)

    def note_pairs(self, pairs):
        """Remember the room:parameter pairs this stage actually loaded."""
        found = []
        seen = set()
        for pair in pairs or []:
            if isinstance(pair, str):
                text = pair.strip()
            else:
                try:
                    room_id, parameter_id = pair
                    text = f"{int(room_id)}:{int(parameter_id)}"
                except (TypeError, ValueError):
                    continue
            if not text or text in seen:
                continue
            seen.add(text)
            found.append(text)
        self.pair_list = tuple(found)

    def emit(self, *, always=False):
        if not self.parts and not always:
            return
        total = (time.perf_counter() - self.started) * 1000
        parts = dict(self.parts)
        timed = ""
        if parts:
            other = total - sum(parts.values())
            if other >= 1:
                parts["other"] = other
            slowest = max(parts, key=parts.get)
            body = " ".join(f"{name}={ms:.1f}ms" for name, ms in parts.items())
            timed = f" slowest={slowest} {body}"
        meta = " ".join(f"{key}={value}" for key, value in self.meta.items())
        pair_text = f" for={','.join(self.pair_list)}" if self.pair_list else ""
        _chart_log.info(
            "%s %s total=%.1fms%s | %s%s",
            self.prefix,
            self.kind,
            total,
            timed,
            meta,
            pair_text,
        )


class _ChartTick:
    def __init__(self, span, name):
        self.span = span
        self.name = name

    def __enter__(self):
        self.started = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.span.add(self.name, self.started)
        return False


class _DictCache:
    """In-memory stand-in used by tests."""

    def __init__(self):
        self.data = {}
        self.reads = []
        self.timeouts = {}

    def get_many(self, keys):
        keys = list(keys)
        self.reads.append(keys)
        return {key: self.data[key] for key in keys if key in self.data}

    def set(self, key, value, timeout=None):
        self.data[key] = value
        self.timeouts[key] = timeout

    def delete_many(self, keys):
        for key in keys:
            self.data.pop(key, None)


def normalize_interval(interval_minutes):
    """Snap to a chart interval. Unknown sizes follow the 15-minute resample."""
    try:
        interval = int(interval_minutes)
    except (TypeError, ValueError):
        return 15
    if interval <= 0:
        return 0
    if interval not in KNOWN_INTERVALS:
        return 15
    return interval


def to_local_naive(timestamp):
    """Europe/Ljubljana wall time without tz, matching resample_measurements."""
    stamp = pd.Timestamp(timestamp)
    if stamp.tzinfo is None:
        return stamp
    return stamp.tz_convert(LOCAL_TZ).tz_localize(None)


def local_to_aware(timestamp):
    """Local naive wall time as an aware datetime for an indexed query."""
    stamp = pd.Timestamp(timestamp)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(LOCAL_TZ)
    else:
        stamp = stamp.tz_convert(LOCAL_TZ)
    return stamp.to_pydatetime()


def floor_bin(timestamp, interval_minutes):
    """Left edge of the resample bin. Origin is local midnight, label left."""
    stamp = pd.Timestamp(timestamp)
    interval = int(interval_minutes)
    if interval >= 1440:
        return stamp.normalize()
    if interval == 60:
        return stamp.floor("h")
    midnight = stamp.normalize()
    minutes = int((stamp - midnight) / pd.Timedelta(minutes=1))
    floored = (minutes // interval) * interval
    return midnight + pd.Timedelta(minutes=floored)


def bin_end(bin_start, interval_minutes):
    start = pd.Timestamp(bin_start)
    if int(interval_minutes) >= 1440:
        return start + pd.Timedelta(days=1)
    return start + pd.Timedelta(minutes=int(interval_minutes))


def _step(interval_minutes):
    if int(interval_minutes) >= 1440:
        return pd.Timedelta(days=1)
    return pd.Timedelta(minutes=int(interval_minutes))


def pack_start_of(bin_start, interval_minutes):
    """Hour that holds a sub-hour bin. Hour and day bins are their own pack."""
    stamp = pd.Timestamp(bin_start)
    if int(interval_minutes) >= 1440:
        return stamp.normalize()
    return stamp.floor("h")


def pack_end_of(pack_start, interval_minutes):
    start = pd.Timestamp(pack_start)
    if int(interval_minutes) >= 1440:
        return start + pd.Timedelta(days=1)
    return start + pd.Timedelta(hours=1)


def pack_key(room_id, parameter_id, interval_minutes, pack_start):
    label = pd.Timestamp(pack_start).strftime("%Y%m%dT%H%M")
    return f"aqc:bins:v1:{int(room_id)}:{int(parameter_id)}:{int(interval_minutes)}:{label}"


def day_section_key(room_id, parameter_id, interval_minutes, day_start):
    label = pd.Timestamp(day_start).strftime("%Y%m%d")
    return f"aqc:day:v1:{int(room_id)}:{int(parameter_id)}:{int(interval_minutes)}:{label}"


def bin_label(bin_start):
    return _fast_label(bin_start)


def _fast_label(timestamp):
    """Same text as ``strftime('%Y%m%dT%H%M')`` without the strftime call."""
    ts = timestamp if isinstance(timestamp, pd.Timestamp) else pd.Timestamp(timestamp)
    return f"{ts.year:04d}{ts.month:02d}{ts.day:02d}T{ts.hour:02d}{ts.minute:02d}"


def _parse_bin_label(label):
    return pd.to_datetime(str(label), format="%Y%m%dT%H%M")


def _label_code(label):
    """``YYYYMMDDTHHMM`` as one integer, so a day section can be an array."""
    return int(label[:8]) * 10000 + int(label[9:])


def _code_label(code):
    code = int(code)
    day, hhmm = divmod(code, 10000)
    return f"{day:08d}T{hhmm:04d}"


def _compact_bins(bins):
    """Sort a label dict into parallel arrays. Empty slots stay, with count 0."""
    length = len(bins)
    codes = np.empty(length, dtype=np.int64)
    sums = np.zeros(length, dtype=np.float64)
    counts = np.zeros(length, dtype=np.int32)
    for index, (label, stored) in enumerate(bins.items()):
        codes[index] = _label_code(label)
        if stored:
            sums[index] = stored[0]
            counts[index] = stored[1]
    order = np.argsort(codes, kind="mergesort")
    return codes[order], sums[order], counts[order]


def _bins_as_dict(payload):
    """Label dict from either the old day section or the compact arrays."""
    if not isinstance(payload, dict):
        return None
    bins = payload.get("bins")
    if isinstance(bins, dict):
        return bins
    if payload.get("codes") is None:
        return None
    restored = {}
    for code, total, count in zip(payload["codes"], payload["sums"], payload["counts"]):
        restored[_code_label(code)] = None if int(count) == 0 else [float(total), int(count)]
    return restored


def _compact_payload(payload):
    bins = _bins_as_dict(payload)
    if bins is None or "start" not in payload or "until" not in payload:
        return None
    codes, sums, counts = _compact_bins(bins)
    return {
        "start": payload["start"],
        "until": payload["until"],
        "codes": codes,
        "sums": sums,
        "counts": counts,
    }


def _bin_table(payload):
    """Dict for an old section, or sorted arrays for a compact one."""
    if not isinstance(payload, dict) or "start" not in payload or "until" not in payload:
        return None
    bins = payload.get("bins")
    if isinstance(bins, dict):
        return bins
    if payload.get("codes") is None:
        return None
    return (payload["codes"], payload["sums"], payload["counts"])


def _section_timeout(until_label, now_local):
    try:
        until = _parse_bin_label(until_label)
    except (TypeError, ValueError):
        return CLOSED_TTL
    return OPEN_TTL if until > pd.Timestamp(now_local) else CLOSED_TTL


def _pack_bins(pack_start, interval_minutes):
    start = pd.Timestamp(pack_start)
    end = pack_end_of(start, interval_minutes)
    step = _step(interval_minutes)
    bins = []
    cursor = start
    while cursor < end:
        bins.append(cursor)
        cursor = cursor + step
    return bins


def _first_complete(start, end, interval):
    """First bin fully inside ``[start, end]``, or None."""
    cursor = floor_bin(start, interval)
    if cursor < start:
        cursor = bin_end(cursor, interval)
    if bin_end(cursor, interval) <= end:
        return cursor
    return None


def _last_complete(start, end, interval):
    """Last bin whose end is still inside ``end``."""
    cursor = floor_bin(end, interval)
    if bin_end(cursor, interval) > end:
        cursor = cursor - _step(interval)
    if cursor >= start and bin_end(cursor, interval) <= end:
        return cursor
    return None


def _bins_between(first, last, interval):
    step = _step(interval)
    cursor = pd.Timestamp(first)
    last = pd.Timestamp(last)
    while cursor <= last:
        yield cursor
        cursor = cursor + step


def _iter_packs(first_bin, last_bin, interval):
    step = pd.Timedelta(days=1) if int(interval) >= 1440 else pd.Timedelta(hours=1)
    cursor = pack_start_of(first_bin, interval)
    last = pack_start_of(last_bin, interval)
    while cursor <= last:
        yield cursor
        cursor = cursor + step


def _is_complete(bin_start, interval, start, end):
    return pd.Timestamp(bin_start) >= start and bin_end(bin_start, interval) <= end


def invalidate_bins(room_id, parameter_id, timestamp, cache_backend=None):
    """Drop every pack and day section that contains this sample."""
    if room_id is None or parameter_id is None or timestamp is None:
        return
    local = to_local_naive(timestamp)
    backend = cache_backend if cache_backend is not None else _django_cache()
    keys = []
    day = pd.Timestamp(local).normalize()
    hour = pd.Timestamp(local).floor("h")
    keys.append(pack_key(room_id, parameter_id, 0, hour))
    keys.append(day_section_key(room_id, parameter_id, 0, day))
    for interval in KNOWN_INTERVALS:
        pack = pack_start_of(floor_bin(local, interval), interval)
        keys.append(pack_key(room_id, parameter_id, interval, pack))
        if interval < 1440:
            keys.append(day_section_key(room_id, parameter_id, interval, day))
    try:
        backend.delete_many(keys)
    except Exception:
        return


def _django_cache():
    from django.core.cache import cache

    return cache


def _get_many(backend, keys):
    found = {}
    keys = list(keys)
    for offset in range(0, len(keys), _GET_CHUNK):
        chunk = keys[offset:offset + _GET_CHUNK]
        try:
            found.update(backend.get_many(chunk) or {})
        except Exception:
            continue
    return found


def _fetch_rows(pairs, start, end):
    """Recorded rows in ``[start, end)``. ``start`` and ``end`` are aware."""
    from dashboard.series_selection import pairs_filter
    from measurements.models import Measurement

    if not pairs or start is None or end is None or end <= start:
        return []
    return list(
        Measurement.objects.filter(
            pairs_filter(pairs),
            timestamp__gte=start,
            timestamp__lt=end,
        ).values_list("timestamp", "value", "sensor__room_id", "parameter_id")
    )


def _resolve_bounds(pairs, start, end):
    if start is not None and end is not None:
        return start, end
    from django.db.models import Max, Min

    from dashboard.series_selection import pairs_filter
    from measurements.models import Measurement

    if not pairs:
        return start, end
    query = Measurement.objects.filter(pairs_filter(pairs))
    if start is not None:
        query = query.filter(timestamp__gte=start)
    if end is not None:
        query = query.filter(timestamp__lte=end)
    found = query.aggregate(start=Min("timestamp"), end=Max("timestamp"))
    return start or found["start"], end or found["end"]


def _aggregate(rows, interval):
    totals = {}
    for timestamp, value, room_id, parameter_id in rows:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        bin_start = floor_bin(to_local_naive(timestamp), interval)
        key = (int(room_id), int(parameter_id), pd.Timestamp(bin_start))
        bucket = totals.get(key)
        if bucket is None:
            totals[key] = [number, 1]
        else:
            bucket[0] += number
            bucket[1] += 1
    return totals


def _assemble_bins(totals, pairs):
    """Wide mean frame plus the mean of the recorded points behind those bins.

    ``DataFrame`` from a dict of timestamp dicts sorts and aligns every label
    in Python. Ten thousand one-minute bins spend most of the chart's frame
    stage there, so the columns are filled from int64 arrays instead.
    """
    from dashboard.series_selection import pair_key

    wanted = {(int(room_id), int(parameter_id)) for room_id, parameter_id in pairs}
    stamps = {}
    values = {}
    order = []
    sums = {}
    counts = {}
    for (room_id, parameter_id, bin_start), (total, count) in totals.items():
        if (room_id, parameter_id) not in wanted or not count:
            continue
        key = pair_key(room_id, parameter_id)
        ns = bin_start.value if isinstance(bin_start, pd.Timestamp) else pd.Timestamp(bin_start).value
        bucket = stamps.get(key)
        if bucket is None:
            stamps[key] = [ns]
            values[key] = [total / count]
            order.append(key)
            sums[key] = float(total)
            counts[key] = int(count)
        else:
            bucket.append(ns)
            values[key].append(total / count)
            sums[key] += float(total)
            counts[key] += int(count)
    means = {key: sums[key] / counts[key] for key in order if counts[key]}
    if not order:
        return pd.DataFrame(), means
    all_ns = np.unique(np.concatenate([np.asarray(stamps[key], dtype=np.int64) for key in order]))
    index = pd.DatetimeIndex(all_ns, name="timestamp")
    data = {}
    width = all_ns.shape[0]
    for key in order:
        column = np.full(width, np.nan)
        column[np.searchsorted(all_ns, np.asarray(stamps[key], dtype=np.int64))] = values[key]
        data[key] = column
    return pd.DataFrame(data, index=index, columns=order), means


def _raw_pivot(rows, pairs):
    from dashboard.series_selection import pair_key

    grouped = {}
    sums = {}
    counts = {}
    for timestamp, value, room_id, parameter_id in rows:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        key = pair_key(int(room_id), int(parameter_id))
        stamp = to_local_naive(timestamp)
        bucket = grouped.setdefault(key, {}).setdefault(stamp, [0.0, 0])
        bucket[0] += number
        bucket[1] += 1
        sums[key] = sums.get(key, 0.0) + number
        counts[key] = counts.get(key, 0) + 1
    columns = {
        key: pd.Series({stamp: total / count for stamp, (total, count) in stamps.items()})
        for key, stamps in grouped.items()
    }
    if not columns:
        return pd.DataFrame(), {}
    frame = pd.DataFrame(columns).sort_index()
    frame.index = pd.DatetimeIndex(frame.index)
    frame.index.name = "timestamp"
    means = {key: sums[key] / counts[key] for key in sums if counts.get(key)}
    return frame, means


def _store_pack(backend, room_id, parameter_id, interval, pack_start, fresh, timeout):
    stored_bins = {}
    for bin_start in _pack_bins(pack_start, interval):
        found = fresh.get((room_id, parameter_id, pd.Timestamp(bin_start)))
        stored_bins[bin_label(bin_start)] = None if not found else [found[0], found[1]]
    try:
        backend.set(
            pack_key(room_id, parameter_id, interval, pack_start),
            {"bins": stored_bins},
            timeout,
        )
    except Exception:
        return stored_bins
    return stored_bins


def _needed_bins(pack_start, first, last, interval):
    pack_last = _pack_bins(pack_start, interval)[-1]
    lo = max(pd.Timestamp(first), pd.Timestamp(pack_start))
    hi = min(pd.Timestamp(last), pack_last)
    if lo > hi:
        return []
    return list(_bins_between(lo, hi, interval))


def _pack_slots(pack_start, interval):
    """``(timestamp, cache label)`` for every bin in one pack."""
    return [(cursor, _fast_label(cursor)) for cursor in _pack_bins(pack_start, interval)]


def _slot_index(pack_starts, first, last, interval):
    """Labels shared by every series. Built once per request, not once per pair."""
    needed = {}
    labels = {}
    if not pack_starts or first is None or last is None:
        return needed, labels
    first_ts = pd.Timestamp(first)
    last_ts = pd.Timestamp(last)
    for pack in pack_starts:
        pack = pd.Timestamp(pack)
        slots = _pack_slots(pack, interval)
        labels[pack] = [label for _ts, label in slots]
        needed[pack] = [slot for slot in slots if first_ts <= slot[0] <= last_ts]
    return needed, labels


def _take_slots(totals, room_id, parameter_id, bins, slots):
    """Copy stored sums into ``totals``. False when any slot label is absent."""
    if isinstance(bins, tuple):
        return _take_coded_slots(totals, room_id, parameter_id, bins, slots)
    pending = []
    for ts, label in slots:
        try:
            stored = bins[label]
        except KeyError:
            return False
        if stored:
            pending.append((ts, stored))
    for ts, stored in pending:
        totals[(room_id, parameter_id, ts)] = [float(stored[0]), int(stored[1])]
    return True


def _take_coded_slots(totals, room_id, parameter_id, table, slots):
    codes, sums, counts = table
    if not slots:
        return True
    if len(codes) == 0:
        return False
    slot_codes = np.empty(len(slots), dtype=np.int64)
    for index, (_ts, label) in enumerate(slots):
        slot_codes[index] = _label_code(label)
    found = np.searchsorted(codes, slot_codes)
    in_range = found < len(codes)
    safe = np.minimum(found, len(codes) - 1)
    if not np.all(in_range & (codes[safe] == slot_codes)):
        return False
    for index, (ts, _label) in enumerate(slots):
        count = int(counts[found[index]])
        if count:
            totals[(room_id, parameter_id, ts)] = [float(sums[found[index]]), count]
    return True


def _union_span(ranges):
    """Merge ``[start, end)`` ranges. None when they leave a gap."""
    ordered = sorted(
        (pd.Timestamp(start), pd.Timestamp(end))
        for start, end in ranges
        if pd.Timestamp(end) > pd.Timestamp(start)
    )
    if not ordered:
        return None
    start, end = ordered[0]
    for nxt, nxt_end in ordered[1:]:
        if nxt > end:
            return None
        if nxt_end > end:
            end = nxt_end
    return start, end


def _use_day_sections(interval, pack_starts):
    return int(interval) < 1440 and len(pack_starts) > DAY_SECTION_PACKS


def _read_day_sections(backend, pairs, pack_starts, first, last, interval, clock, needed_by_pack, now_local):
    """Fill totals from day sections. Return hours those sections already cover."""
    packs = [pd.Timestamp(pack) for pack in pack_starts]
    by_day = {}
    for pack in packs:
        by_day.setdefault(pack.normalize(), []).append(pack)
    key_info = {}
    for day in by_day:
        for room_id, parameter_id in pairs:
            key_info[day_section_key(room_id, parameter_id, interval, day)] = (
                int(room_id),
                int(parameter_id),
                pd.Timestamp(day),
            )
    clock.meta["day_keys"] = len(key_info)
    with clock.time("day_get"):
        cached = _get_many(backend, key_info) if key_info else {}
    totals = {}
    covered = set()
    payloads = {}
    hits = 0
    with clock.time("day_decode"):
        for key, (room_id, parameter_id, day) in key_info.items():
            payload = cached.get(key)
            table = _bin_table(payload)
            if table is None:
                continue
            if isinstance(table, dict):
                compact = _compact_payload(payload)
                if compact is not None:
                    try:
                        backend.set(key, compact, _section_timeout(compact["until"], now_local))
                    except Exception:
                        compact = None
                    if compact is not None:
                        payload = compact
                        table = (compact["codes"], compact["sums"], compact["counts"])
            try:
                cover_start = _parse_bin_label(payload["start"])
                cover_until = _parse_bin_label(payload["until"])
            except (TypeError, ValueError):
                continue
            payloads[(room_id, parameter_id, day)] = payload
            used = False
            for pack in by_day.get(day, []):
                slots = needed_by_pack.get(pack)
                if not slots:
                    continue
                if slots[0][0] < cover_start or slots[-1][0] >= cover_until:
                    continue
                if _take_slots(totals, room_id, parameter_id, table, slots):
                    covered.add((room_id, parameter_id, pack))
                    used = True
            if used:
                hits += 1
    clock.meta["day_hits"] = hits
    return totals, covered, payloads


def _write_day_sections(backend, pairs, pack_starts, hour_bins, day_payloads, interval, now_local):
    """Store one entry per day when this request held more than a day of hours."""
    if not _use_day_sections(interval, pack_starts):
        return
    by_day = {}
    for pack in pack_starts:
        stamp = pd.Timestamp(pack)
        by_day.setdefault(stamp.normalize(), []).append(stamp)
    for day, packs in by_day.items():
        for room_id, parameter_id in pairs:
            owned = []
            for pack in packs:
                bins = hour_bins.get((int(room_id), int(parameter_id), pd.Timestamp(pack)))
                if isinstance(bins, dict):
                    owned.append((pd.Timestamp(pack), bins))
            old = day_payloads.get((int(room_id), int(parameter_id), pd.Timestamp(day)))
            if not owned:
                continue
            merged = {}
            ranges = []
            old_bins = _bins_as_dict(old) if isinstance(old, dict) else None
            if old_bins is not None and "start" in old and "until" in old:
                try:
                    ranges.append((_parse_bin_label(old["start"]), _parse_bin_label(old["until"])))
                    merged.update(old_bins)
                except (TypeError, ValueError):
                    pass
            for pack, bins in owned:
                ranges.append((pack, pack + pd.Timedelta(hours=1)))
                merged.update(bins)
            span = _union_span(ranges)
            if span is None:
                continue
            start, until = span
            timeout = OPEN_TTL if until > pd.Timestamp(now_local) else CLOSED_TTL
            compact = _compact_payload({
                "bins": merged,
                "start": bin_label(start),
                "until": bin_label(until),
            })
            if compact is None:
                continue
            try:
                backend.set(
                    day_section_key(room_id, parameter_id, interval, day),
                    compact,
                    timeout,
                )
            except Exception:
                return


def _raw_label(timestamp):
    ts = timestamp if isinstance(timestamp, pd.Timestamp) else pd.Timestamp(timestamp)
    return (
        f"{ts.year:04d}{ts.month:02d}{ts.day:02d}"
        f"T{ts.hour:02d}{ts.minute:02d}{ts.second:02d}{ts.microsecond:06d}"
    )


def _parse_raw_label(label):
    return pd.to_datetime(str(label), format="%Y%m%dT%H%M%S%f")


def _raw_hours(start_local, end_local):
    """Clock hours that can hold a point in ``[start, end]``."""
    first = pd.Timestamp(start_local).floor("h")
    last = pd.Timestamp(end_local).floor("h")
    hours = []
    cursor = first
    while cursor <= last:
        hours.append(cursor)
        cursor += pd.Timedelta(hours=1)
    return hours


def _wall_naive(timestamp, local_tz):
    """Local wall time as a datetime, without building a Timestamp per row."""
    if timestamp is None:
        return None
    tzinfo = getattr(timestamp, "tzinfo", None)
    if isinstance(timestamp, datetime):
        if tzinfo is None:
            return timestamp
        if isinstance(timestamp, pd.Timestamp):
            return timestamp.tz_convert(LOCAL_TZ).tz_localize(None).to_pydatetime()
        return timestamp.astimezone(local_tz).replace(tzinfo=None)
    stamp = to_local_naive(timestamp)
    if pd.isna(stamp):
        return None
    return stamp.to_pydatetime()


def _split_raw_hours(rows):
    """``(room, parameter, hour)`` to ``{label: [sum, count]}``."""
    packs = {}
    hour_keys = {}
    local_tz = ZoneInfo(LOCAL_TZ)
    for timestamp, value, room_id, parameter_id in rows:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        wall = _wall_naive(timestamp, local_tz)
        if wall is None:
            continue
        label = (
            f"{wall.year:04d}{wall.month:02d}{wall.day:02d}"
            f"T{wall.hour:02d}{wall.minute:02d}{wall.second:02d}{wall.microsecond:06d}"
        )
        hour_id = (wall.year, wall.month, wall.day, wall.hour)
        hour = hour_keys.get(hour_id)
        if hour is None:
            hour = pd.Timestamp(hour_id[0], hour_id[1], hour_id[2], hour_id[3])
            hour_keys[hour_id] = hour
        try:
            key = (int(room_id), int(parameter_id), hour)
        except (TypeError, ValueError):
            continue
        points = packs.get(key)
        if points is None:
            packs[key] = {label: [number, 1]}
            continue
        slot = points.get(label)
        if slot is None:
            points[label] = [number, 1]
        else:
            slot[0] += number
            slot[1] += 1
    return packs


def _civil_ns(year, month, day, hour, minute, second, microsecond):
    """Naive UTC nanoseconds, matching ``Timestamp.value`` for these fields."""
    year = year - (month <= 2)
    era = np.where(year >= 0, year, year - 399) // 400
    yoe = year - era * 400
    doy = (153 * (month + np.where(month > 2, -3, 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    days = era * 146097 + doe - 719468
    return (((days * 24 + hour) * 60 + minute) * 60 + second) * 1_000_000_000 + microsecond * 1000


def _raw_label_ns_slow(labels):
    """Fallback when a label is not the fixed 21-character form."""
    length = len(labels)
    year = np.empty(length, dtype=np.int64)
    month = np.empty(length, dtype=np.int64)
    day = np.empty(length, dtype=np.int64)
    hour = np.empty(length, dtype=np.int64)
    minute = np.empty(length, dtype=np.int64)
    second = np.empty(length, dtype=np.int64)
    micro = np.empty(length, dtype=np.int64)
    ok = np.ones(length, dtype=bool)
    for index, label in enumerate(labels):
        if not isinstance(label, str) or len(label) < 21 or label[8] != "T":
            ok[index] = False
            continue
        try:
            year[index] = int(label[0:4])
            month[index] = int(label[4:6])
            day[index] = int(label[6:8])
            hour[index] = int(label[9:11])
            minute[index] = int(label[11:13])
            second[index] = int(label[13:15])
            micro[index] = int(label[15:21])
        except ValueError:
            ok[index] = False
    return _civil_ns(year, month, day, hour, minute, second, micro), ok


def _raw_label_ns(labels):
    """``YYYYMMDDTHHMMSSFFFFFF`` labels as nanoseconds. Invalid labels are marked off."""
    if not labels:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=bool)
    width = 21
    try:
        raw = np.frombuffer("".join(labels).encode("ascii"), dtype=np.uint8)
    except UnicodeEncodeError:
        return _raw_label_ns_slow(labels)
    if raw.size != len(labels) * width:
        return _raw_label_ns_slow(labels)
    chars = raw.reshape(-1, width)
    digits = np.ones(width, dtype=bool)
    digits[8] = False
    ok = (chars[:, 8] == ord("T")) & np.all(
        (chars[:, digits] >= 48) & (chars[:, digits] <= 57),
        axis=1,
    )
    values = chars.astype(np.int16) - 48

    def take(start, end):
        acc = np.zeros(len(chars), dtype=np.int64)
        for offset in range(start, end):
            acc = acc * 10 + values[:, offset]
        return acc

    ns = _civil_ns(
        take(0, 4), take(4, 6), take(6, 8),
        take(9, 11), take(11, 13), take(13, 15), take(15, 21),
    )
    return ns, ok


def _collapse_points(ns, sums, counts):
    """Sum points that share a timestamp. Last-seen order is kept for ties."""
    order = np.argsort(ns, kind="mergesort")
    ns = ns[order]
    sums = sums[order]
    counts = counts[order]
    if len(ns) <= 1 or np.all(ns[1:] != ns[:-1]):
        return ns, sums, counts
    change = np.empty(len(ns), dtype=bool)
    change[0] = True
    change[1:] = ns[1:] != ns[:-1]
    group = np.cumsum(change) - 1
    return ns[change], np.bincount(group, weights=sums), np.bincount(group, weights=counts)


def _assemble_raw(hour_points, start_local, covered_end):
    """Wide raw frame without building a Series per timestamp."""
    from dashboard.series_selection import pair_key

    grouped = {}
    order = []
    for (room_id, parameter_id, _hour), points in hour_points.items():
        if not isinstance(points, dict):
            continue
        key = pair_key(room_id, parameter_id)
        bucket = grouped.get(key)
        if bucket is None:
            bucket = ([], [], [])
            grouped[key] = bucket
            order.append(key)
        labels, sums, counts = bucket
        for label, stored in points.items():
            if not stored or len(stored) < 2 or not stored[1]:
                continue
            labels.append(label)
            sums.append(float(stored[0]))
            counts.append(float(stored[1]))
    if not order:
        return pd.DataFrame(), {}
    start_ns = pd.Timestamp(start_local).value
    end_ns = pd.Timestamp(covered_end).value
    pieces = []
    means = {}
    for key in order:
        labels, sums, counts = grouped[key]
        if not labels:
            continue
        ns, ok = _raw_label_ns(labels)
        sums = np.asarray(sums, dtype=np.float64)
        counts = np.asarray(counts, dtype=np.float64)
        ok &= (ns >= start_ns) & (ns <= end_ns)
        if not np.any(ok):
            continue
        if not np.all(ok):
            ns, sums, counts = ns[ok], sums[ok], counts[ok]
        ns, sums, counts = _collapse_points(ns, sums, counts)
        total = counts.sum()
        if total:
            means[key] = float(sums.sum() / total)
        pieces.append((key, ns, sums / counts))
    if not pieces:
        return pd.DataFrame(), means
    all_ns = np.unique(np.concatenate([ns for _key, ns, _values in pieces]))
    index = pd.DatetimeIndex(all_ns, name="timestamp")
    data = {}
    keys = []
    width = all_ns.shape[0]
    for key, ns, values in pieces:
        column = np.full(width, np.nan)
        column[np.searchsorted(all_ns, ns)] = values
        data[key] = column
        keys.append(key)
    return pd.DataFrame(data, index=index, columns=keys), means


def _load_raw_pairs(pairs, start_local, end_local, fetch, cache_backend, now=None):
    """All recorded points, read and stored as hour packs and day sections."""
    clock = ChartSpan("bins")
    clock.note_pairs(pairs)
    clock.meta["pairs"] = len(pairs)
    clock.meta["interval"] = 0
    with clock.time("plan"):
        now_local = to_local_naive(now if now is not None else pd.Timestamp.now(tz=LOCAL_TZ))
        covered_end = end_local if end_local <= now_local else now_local
        if covered_end < start_local:
            clock.emit()
            return pd.DataFrame(), {}
        hours = _raw_hours(start_local, covered_end)
    clock.meta["packs"] = len(hours)
    backend = cache_backend if cache_backend is not None else _django_cache()
    by_day = {}
    for hour in hours:
        by_day.setdefault(hour.normalize(), []).append(hour)
    use_days = len(hours) > DAY_SECTION_PACKS
    hour_points = {}
    covered = set()
    day_payloads = {}
    if use_days:
        key_info = {}
        for day in by_day:
            for room_id, parameter_id in pairs:
                key_info[day_section_key(room_id, parameter_id, 0, day)] = (
                    int(room_id),
                    int(parameter_id),
                    pd.Timestamp(day),
                )
        clock.meta["day_keys"] = len(key_info)
        with clock.time("day_get"):
            cached = _get_many(backend, key_info) if key_info else {}
        hits = 0
        with clock.time("day_decode"):
            for key, (room_id, parameter_id, day) in key_info.items():
                payload = cached.get(key)
                stored = payload.get("hours") if isinstance(payload, dict) else None
                if not isinstance(stored, dict) or "start" not in payload or "until" not in payload:
                    continue
                try:
                    cover_start = _parse_bin_label(payload["start"])
                    cover_until = _parse_bin_label(payload["until"])
                except (TypeError, ValueError):
                    continue
                day_payloads[(room_id, parameter_id, day)] = payload
                used = False
                for hour in by_day.get(day, []):
                    if hour < cover_start or hour + pd.Timedelta(hours=1) > cover_until:
                        continue
                    points = stored.get(bin_label(hour))
                    if not isinstance(points, dict):
                        continue
                    hour_points[(room_id, parameter_id, hour)] = points
                    covered.add((room_id, parameter_id, hour))
                    used = True
                if used:
                    hits += 1
        clock.meta["day_hits"] = hits
    else:
        clock.meta["day_keys"] = 0
        clock.meta["day_hits"] = 0

    key_info = {}
    for hour in hours:
        for room_id, parameter_id in pairs:
            if (int(room_id), int(parameter_id), hour) in covered:
                continue
            key_info[pack_key(room_id, parameter_id, 0, hour)] = (
                int(room_id),
                int(parameter_id),
                hour,
            )
    clock.meta["hour_keys"] = len(key_info)
    with clock.time("hour_get"):
        cached = _get_many(backend, key_info) if key_info else {}
    missing = []
    with clock.time("hour_decode"):
        for key, (room_id, parameter_id, hour) in key_info.items():
            payload = cached.get(key)
            points = payload.get("points") if isinstance(payload, dict) else None
            if not isinstance(points, dict):
                missing.append((room_id, parameter_id, hour))
                continue
            hour_points[(room_id, parameter_id, hour)] = points
    clock.meta["hour_hits"] = len(key_info) - len(missing)
    clock.meta["missing"] = len(missing)

    if missing:
        by_hour = {}
        for room_id, parameter_id, hour in missing:
            by_hour.setdefault(pd.Timestamp(hour), []).append((int(room_id), int(parameter_id)))
        groups = []
        current = None
        step = pd.Timedelta(hours=1)
        for hour in sorted(by_hour):
            pair_key_set = tuple(sorted(set(by_hour[hour])))
            if current and current["pairs"] == pair_key_set and hour == current["last"] + step:
                current["hours"].append(hour)
                current["last"] = hour
            else:
                current = {
                    "pairs": pair_key_set,
                    "hours": [hour],
                    "first": hour,
                    "last": hour,
                }
                groups.append(current)
        row_count = 0
        for group in groups:
            group_pairs = list(group["pairs"])
            fetch_end = group["last"] + step
            started = time.perf_counter()
            rows = fetch(
                group_pairs,
                local_to_aware(group["first"]),
                local_to_aware(fetch_end),
            )
            clock.add("db_fetch", started)
            row_count += len(rows)
            started = time.perf_counter()
            fresh = _split_raw_hours(rows)
            clock.add("split", started)
            started = time.perf_counter()
            for hour in group["hours"]:
                timeout = OPEN_TTL if hour + step > now_local else RAW_HOUR_TTL
                for room_id, parameter_id in group_pairs:
                    points = fresh.get((room_id, parameter_id, pd.Timestamp(hour)), {})
                    # An hour with no rows is still a section. Leave it out and
                    # the next request treats it as missing and reads it again.
                    try:
                        backend.set(
                            pack_key(room_id, parameter_id, 0, hour),
                            {"points": points},
                            timeout,
                        )
                    except Exception:
                        pass
                    hour_points[(int(room_id), int(parameter_id), pd.Timestamp(hour))] = points
            clock.add("store", started)
        clock.meta["rows"] = row_count
        clock.meta["queries"] = len(groups)

    if use_days:
        with clock.time("day_write"):
            for day, day_hours in by_day.items():
                for room_id, parameter_id in pairs:
                    owned = []
                    for hour in day_hours:
                        points = hour_points.get((int(room_id), int(parameter_id), pd.Timestamp(hour)))
                        if isinstance(points, dict):
                            owned.append((pd.Timestamp(hour), points))
                    if not owned:
                        continue
                    old = day_payloads.get((int(room_id), int(parameter_id), pd.Timestamp(day)))
                    merged = {}
                    ranges = []
                    if isinstance(old, dict) and isinstance(old.get("hours"), dict) and "start" in old and "until" in old:
                        try:
                            ranges.append((_parse_bin_label(old["start"]), _parse_bin_label(old["until"])))
                            merged.update(old["hours"])
                        except (TypeError, ValueError):
                            pass
                    for hour, points in owned:
                        ranges.append((hour, hour + pd.Timedelta(hours=1)))
                        merged[bin_label(hour)] = points
                    span = _union_span(ranges)
                    if span is None:
                        continue
                    start, until = span
                    timeout = OPEN_TTL if until > pd.Timestamp(now_local) else CLOSED_TTL
                    try:
                        backend.set(
                            day_section_key(room_id, parameter_id, 0, day),
                            {"hours": merged, "start": bin_label(start), "until": bin_label(until)},
                            timeout,
                        )
                    except Exception:
                        continue

    with clock.time("frame"):
        frame, means = _assemble_raw(hour_points, start_local, covered_end)
    clock.meta["bins"] = 0 if frame.empty else len(frame)
    clock.meta["cols"] = 0 if frame.empty else int(frame.shape[1])
    clock.emit()
    return frame, means


def load_binned_pairs(
    pairs,
    start,
    end,
    interval_minutes,
    now=None,
    fetch_rows=None,
    cache_backend=None,
):
    """Bin means for ``(room_id, parameter_id)`` pairs, reusing cached sections.

    A window of up to a day is read as one hour pack per hour. A longer window
    is read as one day section per calendar day, including a still-open day.
    Returns ``(frame, raw_means)``. ``frame`` is indexed by bin start with one
    column per pair key and holds means of the points inside the request.
    ``raw_means`` is the mean of those same points (not of filled bins).
    Interval 0, all recorded values, uses the same hour packs and day sections.
    Each pack holds the points in that clock hour. A window longer than a day
    is read back as one day section per calendar day.
    The window is clipped at ``now`` so a live end a year ahead does not build
    future bins, and the bin that contains now stays partial.
    """
    pairs = list(dict.fromkeys((int(room_id), int(parameter_id)) for room_id, parameter_id in pairs))
    if not pairs:
        return pd.DataFrame(), {}
    interval = normalize_interval(interval_minutes)
    fetch = fetch_rows or _fetch_rows
    if start is None or end is None:
        start, end = _resolve_bounds(pairs, start, end)
    if start is None or end is None:
        return pd.DataFrame(), {}

    start_local = to_local_naive(start)
    end_local = to_local_naive(end)
    if end_local < start_local:
        return pd.DataFrame(), {}
    if interval <= 0:
        return _load_raw_pairs(
            pairs, start_local, end_local, fetch, cache_backend, now=now
        )

    clock = ChartSpan("bins")
    clock.note_pairs(pairs)
    clock.meta["pairs"] = len(pairs)
    clock.meta["interval"] = interval
    with clock.time("plan"):
        now_local = to_local_naive(now if now is not None else pd.Timestamp.now(tz=LOCAL_TZ))
        covered_end = end_local if end_local <= now_local else now_local
        if covered_end < start_local:
            covered_end = start_local

        first = _first_complete(start_local, covered_end, interval)
        last = _last_complete(start_local, covered_end, interval)
        if first is None or last is None or last < first:
            first = last = None

        start_bin = floor_bin(start_local, interval)
        end_bin = floor_bin(covered_end, interval)
        partial = []
        if first is None or start_bin < first:
            partial.append(pd.Timestamp(start_bin))
        if end_bin != start_bin and (last is None or end_bin > last):
            partial.append(pd.Timestamp(end_bin))

        pack_starts = []
        if first is not None:
            pack_starts = list(_iter_packs(first, last, interval))
    clock.meta["packs"] = len(pack_starts)
    with clock.time("slots"):
        needed_by_pack, labels_by_pack = _slot_index(pack_starts, first, last, interval)

    backend = cache_backend if cache_backend is not None else _django_cache()
    day_totals = {}
    covered = set()
    day_payloads = {}
    if _use_day_sections(interval, pack_starts):
        day_totals, covered, day_payloads = _read_day_sections(
            backend, pairs, pack_starts, first, last, interval, clock, needed_by_pack, now_local
        )
    totals = dict(day_totals)
    key_info = {}
    hour_bins = {}
    for pack_start in pack_starts:
        for room_id, parameter_id in pairs:
            if (int(room_id), int(parameter_id), pd.Timestamp(pack_start)) in covered:
                continue
            key_info[pack_key(room_id, parameter_id, interval, pack_start)] = (
                room_id,
                parameter_id,
                pd.Timestamp(pack_start),
            )
    clock.meta["hour_keys"] = len(key_info)
    with clock.time("hour_get"):
        cached = _get_many(backend, key_info) if key_info else {}

    missing = []
    with clock.time("hour_decode"):
        for key, (room_id, parameter_id, pack_start) in key_info.items():
            payload = cached.get(key)
            bins = payload.get("bins") if isinstance(payload, dict) else None
            labels = labels_by_pack.get(pack_start)
            if labels is None:
                labels = [label for _ts, label in _pack_slots(pack_start, interval)]
            if not isinstance(bins, dict) or any(label not in bins for label in labels):
                missing.append((room_id, parameter_id, pack_start))
                continue
            hour_bins[(int(room_id), int(parameter_id), pack_start)] = bins
            slots = needed_by_pack.get(pack_start) or ()
            for ts, label in slots:
                stored = bins.get(label)
                if stored:
                    totals[(room_id, parameter_id, ts)] = [float(stored[0]), int(stored[1])]
    clock.meta["hour_hits"] = len(key_info) - len(missing)
    clock.meta["missing"] = len(missing)

    if missing:
        by_pack = {}
        for room_id, parameter_id, pack_start in missing:
            by_pack.setdefault(pd.Timestamp(pack_start), []).append((int(room_id), int(parameter_id)))
        pack_step = pd.Timedelta(days=1) if interval >= 1440 else pd.Timedelta(hours=1)
        groups = []
        current = None
        for pack_start in sorted(by_pack):
            pair_key_set = tuple(sorted(set(by_pack[pack_start])))
            if (
                current
                and current["pairs"] == pair_key_set
                and pack_start == current["last"] + pack_step
            ):
                current["packs"].append(pack_start)
                current["last"] = pack_start
            else:
                current = {
                    "pairs": pair_key_set,
                    "packs": [pack_start],
                    "first": pack_start,
                    "last": pack_start,
                }
                groups.append(current)
        row_count = 0
        for group in groups:
            group_pairs = list(group["pairs"])
            fetch_end = pack_end_of(group["last"], interval)
            started = time.perf_counter()
            rows = fetch(
                group_pairs,
                local_to_aware(group["first"]),
                local_to_aware(fetch_end),
            )
            clock.add("db_fetch", started)
            row_count += len(rows)
            started = time.perf_counter()
            fresh = _aggregate(rows, interval)
            clock.add("aggregate", started)
            started = time.perf_counter()
            for pack_start in group["packs"]:
                open_pack = pack_end_of(pack_start, interval) > now_local
                timeout = OPEN_TTL if open_pack else CLOSED_TTL
                for room_id, parameter_id in group_pairs:
                    stored_bins = _store_pack(
                        backend,
                        room_id,
                        parameter_id,
                        interval,
                        pack_start,
                        fresh,
                        timeout,
                    )
                    hour_bins[(int(room_id), int(parameter_id), pd.Timestamp(pack_start))] = stored_bins
                    for bin_start in _needed_bins(pack_start, first, last, interval):
                        found = fresh.get((room_id, parameter_id, pd.Timestamp(bin_start)))
                        if found:
                            totals[(room_id, parameter_id, pd.Timestamp(bin_start))] = found
            clock.add("store", started)
        clock.meta["rows"] = row_count
        clock.meta["queries"] = len(groups)

    with clock.time("day_write"):
        _write_day_sections(backend, pairs, pack_starts, hour_bins, day_payloads, interval, now_local)

    if partial:
        # A clipped edge must not use the full cached bin. Query only the
        # overlap, and do not write it back.
        with clock.time("partial"):
            groups = {}
            partial_set = set(partial)
            for bin_start in partial:
                span_start = max(pd.Timestamp(bin_start), start_local)
                span_end = min(bin_end(bin_start, interval), covered_end + pd.Timedelta(microseconds=1))
                if span_end <= span_start:
                    continue
                groups.setdefault((span_start, span_end), []).append(pd.Timestamp(bin_start))
            for (span_start, span_end), _bins in groups.items():
                rows = fetch(
                    pairs,
                    local_to_aware(span_start),
                    local_to_aware(span_end),
                )
                for key, value in _aggregate(rows, interval).items():
                    if key[2] in partial_set and _overlaps_request(key[2], interval, start_local, covered_end):
                        totals[key] = value

    with clock.time("frame"):
        frame, means = _assemble_bins(totals, pairs)
    clock.meta["bins"] = 0 if frame.empty else len(frame)
    clock.meta["cols"] = 0 if frame.empty else int(frame.shape[1])
    clock.emit()
    return frame, means


def _overlaps_request(bin_start, interval, start, end):
    """Keep a partial aggregate only when it is one of the edge bins we asked for."""
    start_bin = floor_bin(start, interval)
    end_bin = floor_bin(end, interval)
    return pd.Timestamp(bin_start) in (pd.Timestamp(start_bin), pd.Timestamp(end_bin))


def load_resampled_pairs(
    pairs,
    start,
    end,
    interval_minutes,
    fill_method="ffill",
    spike_factor=0.0,
    spike_ceiling=None,
    now=None,
    fetch_rows=None,
    cache_backend=None,
    include_unfilled=False,
):
    """Resampled wide frame (pair-key columns) plus raw means of the source points.

    Bin means are stitched first. ``resample_measurements`` then applies the
    same spike, ceiling, and fill rules as a chart that read the rows directly.
    One point per bin makes that second resample keep the mean and rebuild gaps.
    With ``include_unfilled``, also return the frame from before gap filling so
    a formula can tell a real sample from a forward-filled one.
    """
    pairs = list(pairs)
    clock = ChartSpan("resample")
    clock.note_pairs(pairs)
    clock.meta["pairs"] = len(pairs)
    clock.meta["interval"] = normalize_interval(interval_minutes)

    def pack(filled, means, unfilled=None):
        if not include_unfilled:
            return filled, means
        return filled, means, filled if unfilled is None else unfilled

    with clock.time("bins"):
        binned, raw_means = load_binned_pairs(
            pairs,
            start,
            end,
            interval_minutes,
            now=now,
            fetch_rows=fetch_rows,
            cache_backend=cache_backend,
        )
    if binned is None or binned.empty:
        clock.meta["rows"] = 0
        clock.emit()
        return pack(pd.DataFrame(), raw_means, pd.DataFrame())
    # Raw points are already one row per timestamp. Melting them into long
    # form and pivoting back does not change the values when spikes are off.
    try:
        spike = float(spike_factor or 0)
    except (TypeError, ValueError):
        spike = 0.0
    from dashboard.views import apply_fill, parse_spike_ceiling, resample_measurements

    ceiling = parse_spike_ceiling(spike_ceiling)
    if int(clock.meta["interval"]) <= 0 and spike <= 0 and ceiling <= 0:
        clock.meta["rows"] = int(binned.notna().sum().sum())
        clock.meta["out"] = len(binned)
        clock.emit()
        return pack(binned, raw_means, binned)
    with clock.time("melt"):
        long = binned.reset_index()
        index_name = long.columns[0]
        long = long.melt(id_vars=[index_name], var_name="parameter", value_name="value")
        long = long.dropna(subset=["value"])
        long = long.rename(columns={index_name: "timestamp"})
    clock.meta["rows"] = len(long)
    with clock.time("resample"):
        resampled = resample_measurements(
            long,
            normalize_interval(interval_minutes),
            "none" if include_unfilled else fill_method,
            spike_factor=spike_factor,
            spike_ceiling=spike_ceiling,
        )
    if resampled is None or getattr(resampled, "empty", True):
        clock.meta["out"] = 0
        clock.emit()
        return pack(pd.DataFrame(), raw_means, pd.DataFrame())
    resampled.index.name = "timestamp"
    filled = resampled
    unfilled = resampled
    if include_unfilled and int(clock.meta["interval"]) > 0:
        unfilled = resampled
        filled = apply_fill(unfilled, fill_method)
        filled.index.name = "timestamp"
    clock.meta["out"] = len(filled)
    clock.emit()
    return pack(filled, raw_means, unfilled)


def distinct_measurement_pairs(start=None, end=None, room_id=None, parameter_id=None, all_data=False):
    """(room, parameter) pairs with at least one sample in the window.

    A DISTINCT over the window reads every sample. This probes the unique
    (sensor, parameter, timestamp) index and stops at the first hit, once per
    sensor. Calculated parameters are skipped unless one is requested by id:
    they are not stored as measurements.
    """
    from django.db import connection
    from measurements.models import Measurement
    from parameters.models import Parameter
    from sensors.models import Sensor

    sensor_table = Sensor._meta.db_table
    parameter_table = Parameter._meta.db_table
    measurement_table = Measurement._meta.db_table
    filters = []
    params = []
    if room_id is not None:
        filters.append("s.room_id = %s")
        params.append(int(room_id))
    if parameter_id is not None:
        filters.append("p.id = %s")
        params.append(int(parameter_id))
    else:
        filters.append("(p.formula IS NULL OR TRIM(p.formula) = '')")
    sample = ["m.sensor_id = s.id", "m.parameter_id = p.id"]
    if not all_data:
        if start is not None:
            sample.append("m.timestamp >= %s")
            params.append(start)
        if end is not None:
            sample.append("m.timestamp <= %s")
            params.append(end)
    where_sql = " AND ".join(filters) if filters else "TRUE"
    sql = f"""
        SELECT DISTINCT s.room_id, p.id
        FROM {sensor_table} s
        CROSS JOIN {parameter_table} p
        WHERE {where_sql}
          AND (
            SELECT m.id
            FROM {measurement_table} m
            WHERE {" AND ".join(sample)}
            LIMIT 1
          ) IS NOT NULL
        ORDER BY s.room_id, p.id
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    return [(int(room), int(parameter)) for room, parameter in rows if room is not None and parameter is not None]



def present_measurement_pairs(pairs, start=None, end=None, all_data=False):
    """Which of ``pairs`` have at least one sample in the window.

    Each check is ``EXISTS`` on ``(sensor, parameter, timestamp)``, so an empty
    pair is an index lookup. A DISTINCT over the whole window would read every
    sample in the house just to answer the same yes or no.
    """
    wanted = []
    seen = set()
    for room_id, parameter_id in pairs or []:
        if room_id is None or parameter_id is None:
            continue
        key = (int(room_id), int(parameter_id))
        if key in seen:
            continue
        seen.add(key)
        wanted.append(key)
    if not wanted:
        return []

    from measurements.models import Measurement
    from sensors.models import Sensor

    room_ids = {room_id for room_id, _parameter_id in wanted}
    sensor_ids_by_room = {}
    for sensor_id, room_id in Sensor.objects.filter(room_id__in=room_ids).values_list("id", "room_id"):
        sensor_ids_by_room.setdefault(int(room_id), []).append(int(sensor_id))

    found = []
    for room_id, parameter_id in wanted:
        sensor_ids = sensor_ids_by_room.get(room_id)
        if not sensor_ids:
            continue
        query = Measurement.objects.filter(sensor_id__in=sensor_ids, parameter_id=parameter_id)
        if not all_data:
            if start is not None:
                query = query.filter(timestamp__gte=start)
            if end is not None:
                query = query.filter(timestamp__lte=end)
        if query.order_by().exists():
            found.append((room_id, parameter_id))
    return found


def label_frame(resampled, pairs, label_for):
    """Rename pair-key columns with ``label_for(room_id, parameter_id)``."""
    from dashboard.series_selection import pair_key

    if resampled is None or getattr(resampled, "empty", True):
        return pd.DataFrame()
    frame = pd.DataFrame(index=resampled.index)
    used = set()
    seen = set()
    for room_id, parameter_id in pairs:
        key = pair_key(room_id, parameter_id)
        if key in seen or key not in resampled.columns:
            continue
        seen.add(key)
        label = str(label_for(room_id, parameter_id))
        if label in used:
            label = f"{label} ({key})"
        used.add(label)
        frame[label] = resampled[key]
    frame.index.name = "timestamp"
    return frame
