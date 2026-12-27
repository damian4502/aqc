"""REST export of stored measurements.

Raw rows, not the resampled chart series. Defaults to the last 24 hours so a
bare GET does not scan the whole history.

    GET /api/measurements/catalog/
    GET /api/measurements/?room=Kitchen&parameter=co2
    GET /api/measurements/?sensor=3&start=2026-12-01&end=2026-12-02&format=csv
"""

import csv
import io
from datetime import datetime, timedelta

from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET

from measurements.models import Measurement
from parameters.models import Parameter
from rooms.models import Room
from sensors.models import Sensor

DEFAULT_LIMIT = 5000
MAX_LIMIT = 50000
DEFAULT_HOURS = 24

EXPORT_FIELDS = (
    "id",
    "timestamp",
    "value",
    "room",
    "room_id",
    "sensor",
    "sensor_id",
    "location",
    "parameter",
    "parameter_id",
    "identifier",
    "unit",
)


class ExportQuery:
    """Parsed query string for one export request."""

    def __init__(
        self,
        room_tokens,
        sensor_tokens,
        parameter_tokens,
        start,
        end,
        limit,
        offset,
        order,
        export_format,
        error,
    ):
        self.room_tokens = room_tokens
        self.sensor_tokens = sensor_tokens
        self.parameter_tokens = parameter_tokens
        self.start = start
        self.end = end
        self.limit = limit
        self.offset = offset
        self.order = order
        self.export_format = export_format
        self.error = error


def _first(params, *keys):
    for key in keys:
        value = params.get(key)
        if isinstance(value, (list, tuple)):
            value = value[-1] if value else None
        if value is None or str(value).strip() == "":
            continue
        return str(value).strip()
    return None


def _tokens(params, key):
    if hasattr(params, "getlist"):
        raw_values = params.getlist(key)
    else:
        raw = params.get(key, [])
        if raw is None or raw == "":
            raw_values = []
        elif isinstance(raw, (list, tuple)):
            raw_values = list(raw)
        else:
            raw_values = [raw]
    tokens = []
    for value in raw_values:
        for part in str(value).split(","):
            part = part.strip()
            if part:
                tokens.append(part)
    return tokens


def _truthy(value):
    return str(value or "").strip().lower() in {"1", "true", "yes"}


def parse_bound(value, is_end):
    """Parse an ISO datetime or YYYY-MM-DD into an aware datetime.

    A date-only end is the last second of that local day. Returns None when
    the text is not a datetime.
    """
    text = str(value).strip()
    date_only = len(text) == 10 and text[4] == "-" and text[7] == "-"
    dt = parse_datetime(text)
    if dt is None:
        try:
            if date_only:
                dt = datetime.strptime(text, "%Y-%m-%d")
            else:
                dt = datetime.strptime(text[:16].replace("T", " "), "%Y-%m-%d %H:%M")
        except (ValueError, TypeError):
            return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    if date_only and is_end:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=0)
    return dt


def _parse_int(value, label):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None, f"{label} must be an integer"
    return number, None


def parse_export_params(params, now):
    """Turn a query dict into an ExportQuery. ``error`` is set on bad input."""
    limit = DEFAULT_LIMIT
    limit_raw = _first(params, "limit")
    if limit_raw is not None:
        limit, error = _parse_int(limit_raw, "limit")
        if error:
            return _failed(error)
        if limit < 1 or limit > MAX_LIMIT:
            return _failed(f"limit must be between 1 and {MAX_LIMIT}")

    offset = 0
    offset_raw = _first(params, "offset")
    if offset_raw is not None:
        offset, error = _parse_int(offset_raw, "offset")
        if error:
            return _failed(error)
        if offset < 0:
            return _failed("offset must be 0 or greater")

    order = (_first(params, "order") or "asc").lower()
    if order not in {"asc", "desc"}:
        return _failed("order must be asc or desc")

    export_format = (_first(params, "format") or "json").lower()
    if export_format not in {"json", "csv"}:
        return _failed("format must be json or csv")

    start_raw = _first(params, "start", "start_date")
    end_raw = _first(params, "end", "end_date")
    start = parse_bound(start_raw, is_end=False) if start_raw else None
    end = parse_bound(end_raw, is_end=True) if end_raw else None
    if start_raw and start is None:
        return _failed("Invalid start")
    if end_raw and end is None:
        return _failed("Invalid end")
    if start and end and start > end:
        return _failed("start must be before end")

    # A bare call exports the last day. all=true drops that window.
    # An explicit start with no end runs through "now".
    if not _truthy(_first(params, "all")):
        if start is None and end is None:
            end = now
            start = now - timedelta(hours=DEFAULT_HOURS)
        elif start is not None and end is None:
            end = now

    return ExportQuery(
        room_tokens=_tokens(params, "room"),
        sensor_tokens=_tokens(params, "sensor"),
        parameter_tokens=_tokens(params, "parameter"),
        start=start,
        end=end,
        limit=limit,
        offset=offset,
        order=order,
        export_format=export_format,
        error=None,
    )


def _failed(message):
    return ExportQuery([], [], [], None, None, DEFAULT_LIMIT, 0, "asc", "json", message)


def resolve_named_ids(tokens, rows, fields):
    """Match tokens to row ids.

    A numeric token is an id. Anything else must match one of ``fields``
    case-insensitively. Returns ``(ids, missing_tokens)``.
    """
    if not tokens:
        return [], []
    by_id = {}
    indexes = {field: {} for field in fields}
    for row in rows:
        by_id[int(row.id)] = row
        for field in fields:
            key = str(getattr(row, field) or "").strip().lower()
            if key and key not in indexes[field]:
                indexes[field][key] = row

    ids = []
    missing = []
    for token in tokens:
        if token.isdigit():
            row_id = int(token)
            if row_id not in by_id:
                missing.append(token)
            else:
                ids.append(row_id)
            continue
        found = None
        for field in fields:
            found = indexes[field].get(token.lower())
            if found is not None:
                break
        if found is None:
            missing.append(token)
        else:
            ids.append(int(found.id))
    return _unique(ids), missing


def _unique(ids):
    seen = set()
    unique = []
    for row_id in ids:
        if row_id not in seen:
            seen.add(row_id)
            unique.append(row_id)
    return unique


def lookup_room_ids(tokens):
    if not tokens:
        return [], None
    ids, missing = resolve_named_ids(tokens, Room.objects.all(), ("name",))
    if missing:
        return None, f"Unknown room: {', '.join(missing)}"
    return ids, None


def lookup_parameter_ids(tokens):
    if not tokens:
        return [], None
    ids, missing = resolve_named_ids(
        tokens,
        Parameter.objects.all(),
        ("identifier", "name"),
    )
    if missing:
        return None, f"Unknown parameter: {', '.join(missing)}"
    return ids, None


def lookup_sensor_ids(tokens):
    if not tokens:
        return [], None
    ids = []
    bad = []
    for token in tokens:
        if not token.isdigit():
            bad.append(token)
        else:
            ids.append(int(token))
    if bad:
        return None, f"Sensor must be an id: {', '.join(bad)}"
    ids = _unique(ids)
    found = set(Sensor.objects.filter(id__in=ids).values_list("id", flat=True))
    missing = [str(row_id) for row_id in ids if row_id not in found]
    if missing:
        return None, f"Unknown sensor: {', '.join(missing)}"
    return ids, None


def json_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def measurement_to_row(measurement):
    sensor = measurement.sensor
    room = sensor.room
    parameter = measurement.parameter
    timestamp = measurement.timestamp
    if timezone.is_aware(timestamp):
        timestamp = timezone.localtime(timestamp)
    return {
        "id": measurement.id,
        "timestamp": timestamp.isoformat(),
        "value": json_number(measurement.value),
        "room": room.name,
        "room_id": room.id,
        "sensor": sensor.name,
        "sensor_id": sensor.id,
        "location": sensor.location,
        "parameter": parameter.name,
        "parameter_id": parameter.id,
        "identifier": parameter.identifier,
        "unit": parameter.unit or "",
    }


def rows_to_csv(rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def _error(message, status=400):
    return JsonResponse({"error": message}, status=status, json_dumps_params={"ensure_ascii": False})


def _page_path(request, offset):
    query = request.GET.copy()
    query["offset"] = str(offset)
    encoded = query.urlencode()
    if not encoded:
        return request.path
    return f"{request.path}?{encoded}"


def _filtered_page(spec, room_ids, sensor_ids, parameter_ids):
    qs = Measurement.objects.select_related("sensor", "sensor__room", "parameter")
    if room_ids:
        qs = qs.filter(sensor__room_id__in=room_ids)
    if sensor_ids:
        qs = qs.filter(sensor_id__in=sensor_ids)
    if parameter_ids:
        qs = qs.filter(parameter_id__in=parameter_ids)
    if spec.start is not None:
        qs = qs.filter(timestamp__gte=spec.start)
    if spec.end is not None:
        qs = qs.filter(timestamp__lte=spec.end)
    direction = "" if spec.order == "asc" else "-"
    qs = qs.order_by(f"{direction}timestamp", f"{direction}id")
    total = qs.count()
    page = qs[spec.offset:spec.offset + spec.limit]
    return [measurement_to_row(row) for row in page], total


@require_GET
def export_measurements(request):
    """Export measurements as JSON (default) or CSV."""
    spec = parse_export_params(request.GET, timezone.now())
    if spec.error:
        return _error(spec.error)

    room_ids, error = lookup_room_ids(spec.room_tokens)
    if error:
        return _error(error)
    parameter_ids, error = lookup_parameter_ids(spec.parameter_tokens)
    if error:
        return _error(error)
    sensor_ids, error = lookup_sensor_ids(spec.sensor_tokens)
    if error:
        return _error(error)

    rows, total = _filtered_page(spec, room_ids, sensor_ids, parameter_ids)

    if spec.export_format == "csv":
        # BOM so Excel opens non-ASCII room names correctly.
        response = HttpResponse(
            "\ufeff" + rows_to_csv(rows),
            content_type="text/csv; charset=utf-8",
        )
        response["Content-Disposition"] = 'attachment; filename="measurements.csv"'
        response["X-Total-Count"] = str(total)
        return response

    next_offset = spec.offset + spec.limit
    payload = {
        "count": len(rows),
        "total": total,
        "limit": spec.limit,
        "offset": spec.offset,
        "order": spec.order,
        "start": spec.start.isoformat() if spec.start else None,
        "end": spec.end.isoformat() if spec.end else None,
        "next": None if next_offset >= total else _page_path(request, next_offset),
        "results": rows,
    }
    return JsonResponse(payload, json_dumps_params={"ensure_ascii": False})


@require_GET
def export_catalog(request):
    """Rooms, parameters, and sensors so a client can discover filter ids."""
    rooms = [
        {"id": room.id, "name": room.name}
        for room in Room.objects.all().order_by("name")
    ]
    parameters = [
        {
            "id": parameter.id,
            "identifier": parameter.identifier,
            "name": parameter.name,
            "unit": parameter.unit or "",
        }
        for parameter in Parameter.objects.all().order_by("name")
    ]
    sensors = []
    queryset = Sensor.objects.select_related("room", "parameter").order_by(
        "room__name", "name", "id"
    )
    for sensor in queryset:
        sensors.append(
            {
                "id": sensor.id,
                "name": sensor.name,
                "location": sensor.location,
                "room_id": sensor.room_id,
                "room": sensor.room.name,
                "parameter_id": sensor.parameter_id,
                "parameter": sensor.parameter.name,
                "identifier": sensor.parameter.identifier,
            }
        )
    return JsonResponse(
        {"rooms": rooms, "parameters": parameters, "sensors": sensors},
        json_dumps_params={"ensure_ascii": False},
    )
