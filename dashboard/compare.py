"""Overlay comparison helpers for room × parameter time series.

Pure functions (no Django requests) so normalize / axis assignment can be
unit-tested without a database. The view lives here too to keep views.py
from growing further; urls.py imports compare_view directly.
"""

from __future__ import annotations

import json
import time

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from dashboard.chart_colors import PALETTE as SERIES_COLORS
from dashboard.correlations import make_series_label


MAX_SERIES = 48
MAX_EVENTS = 30
VALID_NORMALIZE = ("off", "minmax", "zscore")
DEFAULT_NORMALIZE = "minmax"

def parse_normalize(value, default=DEFAULT_NORMALIZE) -> str:
    """Return a valid normalize mode."""
    mode = str(value or default).strip().lower()
    if mode in ("raw", "none", ""):
        return "off"
    if mode in VALID_NORMALIZE:
        return mode
    return default


def series_stats(frame: pd.DataFrame) -> list:
    """Per-column min / max / mean / std / last / n from a raw (unnormalized) frame.

    std is the sample standard deviation (n − 1). A single sample has no std.
    """
    rows = []
    if frame is None or frame.empty:
        return rows
    for col in frame.columns:
        series = pd.to_numeric(frame[col], errors="coerce")
        valid = series.dropna()
        last = valid.iloc[-1] if not valid.empty else None
        std = None
        if valid.shape[0] >= 2:
            std = float(valid.std(ddof=1))
        rows.append(
            {
                "label": str(col),
                "n": int(valid.shape[0]),
                "min": None if valid.empty else float(valid.min()),
                "max": None if valid.empty else float(valid.max()),
                "mean": None if valid.empty else float(valid.mean()),
                "std": std,
                "last": None if last is None else float(last),
            }
        )
    return rows


def recorded_averages(frame, key_column="parameter", value_column="value") -> dict:
    """Mean of recorded measurements for each series, before resampling and fill.

    Duplicate timestamps both count. Forward-filled gaps do not.
    """
    if frame is None or getattr(frame, "empty", True):
        return {}
    if key_column not in frame.columns or value_column not in frame.columns:
        return {}
    values = pd.to_numeric(frame[value_column], errors="coerce")
    grouped = values.groupby(frame[key_column]).mean()
    return {
        str(key): float(value)
        for key, value in grouped.items()
        if pd.notna(value)
    }


def normalize_frame(frame: pd.DataFrame, mode: str = DEFAULT_NORMALIZE) -> pd.DataFrame:
    """Return a copy of `frame` scaled according to `mode`.

    off     — values unchanged
    minmax  — each column independently mapped to [0, 1]; constant → 0.5
    zscore  — (x - mean) / std (population); constant → 0
    """
    mode = parse_normalize(mode)
    if frame is None or frame.empty or mode == "off":
        return frame.copy() if frame is not None else pd.DataFrame()

    out = frame.copy()
    for col in out.columns:
        series = pd.to_numeric(out[col], errors="coerce")
        valid = series.dropna()
        if valid.empty:
            out[col] = series
            continue
        if mode == "minmax":
            lo = float(valid.min())
            hi = float(valid.max())
            if hi == lo:
                out[col] = series.map(lambda v: np.nan if pd.isna(v) else 0.5)
            else:
                out[col] = (series - lo) / (hi - lo)
        else:  # zscore
            mu = float(valid.mean())
            sigma = float(valid.std(ddof=0))
            if sigma == 0 or np.isnan(sigma):
                out[col] = series.map(lambda v: np.nan if pd.isna(v) else 0.0)
            else:
                out[col] = (series - mu) / sigma
    return out


def unit_axis_map(units_by_label: dict, mode: str):
    """Assign Plotly y-axis ids when plotting raw values.

    Dual axis only when normalize is off and exactly two distinct units
    are present. Otherwise every series uses yaxis 'y'.
    Returns (axis_by_label, axis_titles, dual).
    """
    mode = parse_normalize(mode)
    labels = list(units_by_label.keys())
    if mode != "off":
        return {label: "y" for label in labels}, {}, False

    unique = []
    for unit in units_by_label.values():
        key = unit or ""
        if key not in unique:
            unique.append(key)
    if len(unique) != 2:
        return {label: "y" for label in labels}, {}, False

    axis_for_unit = {unique[0]: "y", unique[1]: "y2"}
    axis_by_label = {
        label: axis_for_unit[unit or ""] for label, unit in units_by_label.items()
    }
    titles = {"y": unique[0] or "Value", "y2": unique[1] or "Value"}
    return axis_by_label, titles, True


def downsample_frame(frame: pd.DataFrame, max_points: int = 2500) -> pd.DataFrame:
    """Thin a resampled frame so Plotly stays responsive on long ranges."""
    if frame is None or frame.empty:
        return frame
    n = len(frame)
    if n <= max_points:
        return frame
    step = max(1, n // max_points)
    return frame.iloc[::step]


def _yaxis_title(mode: str, dual: bool, single_unit: str) -> str:
    if mode == "minmax":
        return "Min–max (0–1)"
    if mode == "zscore":
        return "Z-score"
    return single_unit or "Value"


def legend_row_count(labels, chars_per_row=64) -> int:
    """Estimate how many rows a horizontal legend needs.

    Long room/parameter names usually take a whole row, so the title needs
    margin of its own or it is drawn on top of the first legend item.
    """
    if labels is None:
        labels = []
    else:
        labels = list(labels)
    if not labels:
        return 1
    rows = 1
    used = 0
    for label in labels:
        need = min(len(str(label)) + 6, chars_per_row)
        if used and used + need > chars_per_row:
            rows += 1
            used = need
        else:
            used += need
    return rows


def compare_csv_response(frame, filename):
    """CSV download. An empty frame still downloads, so the browser does not open the page."""
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    if frame is None or getattr(frame, "empty", True):
        response.write("timestamp\n")
        return response
    export = frame.copy()
    export.index.name = "timestamp"
    export.to_csv(response, float_format="%.4f")
    return response


def compare_csv_filename(normalize, interval_minutes):
    from dashboard.views import is_raw_interval

    span = "all_points" if is_raw_interval(interval_minutes) else f"{int(interval_minutes)}min"
    return f"compare_{normalize}_{span}.csv"


def compare_chrome(labels) -> tuple[int, int]:
    """Top margin and figure height that keep the title above the legend."""
    rows = legend_row_count(labels)
    top = 72 + 36 * rows
    height = 540 + top
    return top, height


def _as_float(value):
    """JSON/Plotly-safe float. NaN and None become None."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if np.isnan(number) or np.isinf(number):
        return None
    return number


def _fmt_hover_raw(value) -> str:
    """Compact raw-value label for hover customdata."""
    number = _as_float(value)
    if number is None:
        return "—"
    if abs(number) >= 100:
        return f"{number:.1f}"
    return f"{number:.3f}"


def _numeric_values(values):
    """Float array. Missing values stay NaN so Plotly breaks the line there."""
    if hasattr(values, "to_numpy"):
        return np.asarray(values.to_numpy(dtype=float, na_value=np.nan), dtype=float)
    return np.asarray(values, dtype=float)


def build_compare_figure(
    plotted,
    raw=None,
    units_by_label=None,
    mode="minmax",
    events=None,
    title="Charts",
    individual_timeline=False,
    dash_labels=None,
    color_by_label=None,
):
    """Dark overlay of selected series. Hover always includes the raw value.

    individual_timeline plots each series on its own timestamps (no shared
    bin index), which is what "all recorded values" needs.
    """
    if plotted is None or plotted.empty:
        return go.Figure()

    mode = parse_normalize(mode)
    units_by_label = units_by_label or {str(col): "" for col in plotted.columns}
    axis_by_label, axis_titles, dual = unit_axis_map(units_by_label, mode)
    raw_frame = raw if raw is not None else plotted
    dashed = set(dash_labels or ())

    unique_units = []
    for unit in units_by_label.values():
        key = unit or ""
        if key not in unique_units:
            unique_units.append(key)
    primary_unit = unique_units[0] if unique_units else ""

    fig = go.Figure()
    custom_colors = color_by_label or {}
    from dashboard.chart_colors import distinct_line_colors

    resolved_colors = distinct_line_colors(
        [custom_colors.get(str(col), "") for col in plotted.columns],
        fallback=SERIES_COLORS,
    )
    for index, col in enumerate(plotted.columns):
        label = str(col)
        raw_col = raw_frame[col] if col in getattr(raw_frame, "columns", []) else plotted[col]
        series_y = plotted[col]
        if individual_timeline:
            series_y = series_y.dropna()
            if series_y.empty:
                continue
            if hasattr(raw_col, "reindex"):
                raw_col = raw_col.reindex(series_y.index)
            x_values = series_y.index.to_numpy()
        else:
            x_values = plotted.index.to_numpy()
        y_values = _numeric_values(series_y)
        raw_values = _numeric_values(raw_col)
        unit = units_by_label.get(label, "") or ""
        color = resolved_colors[index] or SERIES_COLORS[index % len(SERIES_COLORS)]
        safe_unit = unit.replace("%", "%%")
        fig.add_trace(
            go.Scattergl(
                x=x_values,
                y=y_values,
                name=label,
                mode="lines",
                line=dict(width=2.4, color=color, dash="dash" if label in dashed else "solid"),
                yaxis=axis_by_label.get(label, "y"),
                customdata=raw_values,
                hovertemplate=(
                    "%{fullData.name}<br>"
                    "%{x|%d %b %Y %H:%M}<br>"
                    "Plotted: %{y:.3f}<br>"
                    f"Raw: %{{customdata:.3f}} {safe_unit}<extra></extra>"
                ),
            )
        )

    y_title = axis_titles.get("y") if dual else _yaxis_title(mode, dual, primary_unit)
    layout_axes = dict(
        xaxis=dict(title="Time", gridcolor="rgba(148,163,184,0.15)", zeroline=False),
        yaxis=dict(
            title=y_title or "Value",
            gridcolor="rgba(148,163,184,0.15)",
            zeroline=False,
            side="left",
        ),
    )
    if dual:
        layout_axes["yaxis2"] = dict(
            title=axis_titles.get("y2") or "Value",
            overlaying="y",
            side="right",
            gridcolor="rgba(148,163,184,0.08)",
            zeroline=False,
        )

    top, height = compare_chrome(plotted.columns)
    fig.update_layout(
        title=dict(
            text=title,
            x=0,
            xanchor="left",
            xref="container",
            y=1,
            yanchor="top",
            yref="container",
            pad=dict(t=8, l=4, b=0),
        ),
        height=height,
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, xanchor="left"),
        margin=dict(l=60, r=70 if dual else 40, t=top, b=50),
        **layout_axes,
    )

    shapes = []
    annotations = []
    for event in (events or [])[:MAX_EVENTS]:
        ts = event.get("timestamp")
        if ts is None:
            continue
        color = event.get("color") or "#10b981"
        title_text = event.get("title") or "Event"
        shapes.append(
            dict(
                type="line",
                xref="x",
                yref="paper",
                x0=ts,
                x1=ts,
                y0=0,
                y1=1,
                line=dict(width=2.0, dash="dashdot", color=color),
            )
        )
        annotations.append(
            dict(
                x=ts,
                yref="paper",
                y=1.06,
                text=title_text,
                showarrow=False,
                xanchor="center",
                yanchor="bottom",
                font=dict(size=12, color=color),
                bgcolor="rgba(15, 23, 42, 0.92)",
                bordercolor=color,
                borderwidth=1,
                borderpad=4,
            )
        )
    if shapes:
        fig.update_layout(shapes=shapes, annotations=annotations)
    return fig


def known_chart_pairs(request):
    """Room/parameter pairs that have at least one stored sample.

    Used when Charts expands All, so empty combinations are not added.
    The set changes only when a new pair appears, so it is cached briefly.
    """
    from django.core.cache import cache
    from django.http import JsonResponse

    from dashboard.bin_cache import distinct_measurement_pairs

    key = "chart_known_pairs_v1"
    pairs = cache.get(key)
    if pairs is None:
        pairs = [
            f"{room_id}:{parameter_id}"
            for room_id, parameter_id in distinct_measurement_pairs(all_data=True)
        ]
        cache.set(key, pairs, 300)
    return JsonResponse({"pairs": pairs})


def compare_view(request):
    """Plot any room × parameter combination on a single overlay chart."""
    import json

    from dashboard.chart_range import (
        active_quick_key,
        load_chart_range_mode,
        resolve_chart_range,
        save_chart_range_to_session,
    )
    from dashboard.chart_templates import (
        active_template_name,
        clean_template_name,
        delete_named_template,
        find_named_template,
        list_templates,
        remember_active_template,
        save_named_template,
        url_for_selection,
        url_without,
    )
    from dashboard.series_selection import (
        encode_diff_entry,
        encode_series_entry,
        evaluate_formula,
        expand_series_pairs,
        formula_source,
        formula_unit_of,
        iter_series,
        pair_key,
        pairs_filter,
        parse_difference_entries,
        parse_id_list,
        parse_series_entries,
    )
    from dashboard.views import (
        DEFAULT_RESAMPLE_MINUTES,
        apply_dark_theme,
        is_raw_interval,
        parse_interval_minutes,
        parse_spike_factor,
        remember_spike_ceiling,
        format_spike_ceiling,
        resample_measurements,
        want_chart_events,
        want_all_chart_events,
        chart_event_queryset,
    )
    from measurements.models import Measurement
    from parameters.models import Parameter
    from rooms.models import Room, RoomGroup

    rooms = list(Room.objects.all().order_by("order", "name"))
    parameters = list(Parameter.objects.all())
    groups = list(RoomGroup.objects.prefetch_related("rooms").order_by("name"))
    valid_room_ids = {room.id for room in rooms}
    valid_parameter_ids = {param.id for param in parameters}

    TEMPLATE_KEY = "compare_templates"
    ACTIVE_TEMPLATE_KEY = "compare_active_template"
    PERIOD_KEYS = (
        "start",
        "end",
        "all",
        "range_mode",
        "quick",
        "quickh",
        "zoomed",
    )
    SETTING_KEYS = (
        "interval",
        "fill_method",
        "spike_factor",
        "spike_ceiling",
        "normalize",
        "events",
        "events_all",
    )

    def template_settings():
        return {key: request.GET.get(key, "") for key in SETTING_KEYS}

    selected_room_ids = parse_id_list(request.GET.getlist("room"))
    selected_parameter_ids = parse_id_list(request.GET.getlist("parameter"))
    series_entries = parse_series_entries(
        request.GET.getlist("series"), valid_room_ids, valid_parameter_ids
    )
    diff_entries = parse_difference_entries(
        request.GET.getlist("diff"), valid_room_ids, valid_parameter_ids
    )

    save_name = clean_template_name(request.GET.get("template_name"))
    delete_name = clean_template_name(request.GET.get("template_delete"))
    load_name = clean_template_name(request.GET.get("load_template"))
    if request.GET.get("template_action") == "save":
        if save_name:
            save_named_template(
                request.session,
                TEMPLATE_KEY,
                save_name,
                {
                    "rooms": selected_room_ids,
                    "parameters": selected_parameter_ids,
                    "series": [encode_series_entry(pair, enabled) for pair, enabled in series_entries],
                    "diffs": [encode_diff_entry(node, enabled) for node, enabled in diff_entries],
                    "settings": template_settings(),
                },
            )
            remember_active_template(request.session, ACTIVE_TEMPLATE_KEY, save_name)
        return redirect(url_without(request))
    if delete_name:
        delete_named_template(request.session, TEMPLATE_KEY, delete_name)
        if clean_template_name(request.session.get(ACTIVE_TEMPLATE_KEY)) == delete_name:
            remember_active_template(request.session, ACTIVE_TEMPLATE_KEY, "")
        return redirect(url_without(request))
    if load_name:
        stored = find_named_template(request.session, TEMPLATE_KEY, load_name)
        if not stored:
            return redirect(url_without(request))
        remember_active_template(request.session, ACTIVE_TEMPLATE_KEY, load_name)
        selected_room_ids = parse_id_list(stored.get("rooms") or [])
        selected_parameter_ids = parse_id_list(stored.get("parameters") or [])
        series_entries = parse_series_entries(
            stored.get("series") or [], valid_room_ids, valid_parameter_ids
        )
        diff_entries = parse_difference_entries(
            stored.get("diffs") or [], valid_room_ids, valid_parameter_ids
        )
        stored_settings = stored.get("settings") if isinstance(stored.get("settings"), dict) else None
        return redirect(
            url_for_selection(
                request,
                selected_room_ids,
                selected_parameter_ids,
                [encode_series_entry(pair, enabled) for pair, enabled in series_entries],
                [encode_diff_entry(node, enabled) for node, enabled in diff_entries],
                PERIOD_KEYS if stored_settings is not None else PERIOD_KEYS + SETTING_KEYS,
                overrides=stored_settings,
            )
        )

    enabled_explicit = [pair for pair, enabled in series_entries if enabled]
    enabled_diffs = [spec for spec, enabled in diff_entries if enabled]

    has_query_selection = bool(
        selected_room_ids or selected_parameter_ids or series_entries or diff_entries
    )
    explicit_form = has_query_selection or request.GET.get("selection") == "1"
    if explicit_form:
        request.session["compare_rooms"] = selected_room_ids
        request.session["compare_parameters"] = selected_parameter_ids
        request.session["compare_series"] = [
            encode_series_entry(pair, enabled) for pair, enabled in series_entries
        ]
        request.session["compare_diffs"] = [
            encode_diff_entry(node, enabled) for node, enabled in diff_entries
        ]
    elif not request.GET:
        selected_room_ids = parse_id_list(request.session.get("compare_rooms") or [])
        selected_parameter_ids = parse_id_list(request.session.get("compare_parameters") or [])
        series_entries = parse_series_entries(
            request.session.get("compare_series") or [],
            valid_room_ids,
            valid_parameter_ids,
        )
        diff_entries = parse_difference_entries(
            request.session.get("compare_diffs") or [],
            valid_room_ids,
            valid_parameter_ids,
        )
        enabled_explicit = [pair for pair, enabled in series_entries if enabled]
        enabled_diffs = [spec for spec, enabled in diff_entries if enabled]

    if "normalize" in request.GET:
        normalize = parse_normalize(request.GET.get("normalize"))
        request.session["compare_normalize"] = normalize
    else:
        normalize = parse_normalize(request.session.get("compare_normalize"))

    show_events = want_chart_events(request)
    show_all_events = want_all_chart_events(request)
    start_date, end_date, all_data = resolve_chart_range(request, default_hours=168)
    if start_date and end_date:
        save_chart_range_to_session(request, start_date, end_date)

    interval_raw = request.GET.get("interval", None)
    if interval_raw is None:
        interval_raw = request.session.get("resample_interval", DEFAULT_RESAMPLE_MINUTES)
    interval_minutes = parse_interval_minutes(interval_raw, default=DEFAULT_RESAMPLE_MINUTES)
    fill_method = request.GET.get(
        "fill_method", request.session.get("resample_fill_method", "ffill")
    )
    if "spike_factor" in request.GET:
        spike_factor = parse_spike_factor(request.GET.get("spike_factor"))
    elif "ignore_spikes" in request.GET:
        spike_factor = parse_spike_factor(request.GET.get("ignore_spikes"), default=0.0)
    else:
        spike_factor = parse_spike_factor(request.session.get("spike_factor"), default=0.0)
        if spike_factor == 0.0 and request.session.get("ignore_spikes"):
            spike_factor = 2.5

    request.session["resample_interval"] = interval_minutes
    request.session["resample_fill_method"] = fill_method
    request.session["spike_factor"] = spike_factor
    spike_ceiling = remember_spike_ceiling(request)

    room_by_id = {room.id: room for room in rooms}
    parameter_by_id = {param.id: param for param in parameters}
    from dashboard.parameter_formula import partition_parameters

    calculated_ids = {
        param.id for param in parameters
        if param.is_calculated and not param.is_room_bound
    }
    measured_parameter_ids, measured_explicit, calculated_series_ids = partition_parameters(
        selected_parameter_ids, enabled_explicit, calculated_ids
    )
    series_pairs = expand_series_pairs(
        selected_room_ids, measured_parameter_ids, measured_explicit
    )
    disabled_explicit = {pair for pair, enabled in series_entries if not enabled}
    series_pairs = [pair for pair in series_pairs if pair not in disabled_explicit]
    requested_pairs = list(series_pairs)
    room_bound_ids = {param.id for param in parameters if param.is_room_bound}
    # The HTML page only draws the form. The chart request checks which of
    # the selected pairs actually have samples, one index lookup each.
    page_format = (request.GET.get("format") or "").strip().lower()
    if series_pairs and page_format in ("json", "csv"):
        from dashboard.bin_cache import present_measurement_pairs
        from dashboard.request_timing import tick

        with tick("present"):
            present = set(present_measurement_pairs(
                series_pairs,
                None if all_data else start_date,
                None if all_data else end_date,
                all_data=all_data,
            ))
        series_pairs = [
            pair for pair in series_pairs
            if pair[1] in room_bound_ids or pair in present
        ]
    pair_room_ids = {room_id for room_id, _param_id in series_pairs}
    pair_parameter_ids = {param_id for _room_id, param_id in series_pairs}
    pair_rooms = [room for room in rooms if room.id in pair_room_ids]
    pair_parameters = [param for param in parameters if param.id in pair_parameter_ids]
    include_room = len(pair_rooms) != 1
    include_parameter = len(pair_parameters) != 1
    difference_specs = enabled_diffs
    n_series_selected = len(series_pairs) + len(calculated_series_ids) + len(difference_specs)
    selected_series = []
    seen_chips = set()

    def add_pair_chip(room_id, param_id, enabled):
        param = parameter_by_id.get(param_id)
        room = room_by_id.get(room_id)
        if param is None or room is None:
            return
        if param.is_calculated and not param.is_room_bound:
            add_calculated_chip(param_id, enabled)
            return
        key = pair_key(room_id, param_id)
        if key in seen_chips:
            return
        seen_chips.add(key)
        selected_series.append({
            "room_id": room_id,
            "parameter_id": param_id,
            "room_name": room.name,
            "parameter_name": param.name,
            "unit": param.unit or "",
            "key": key,
            "enabled": enabled,
            "calculated": False,
        })

    def add_calculated_chip(param_id, enabled):
        param = parameter_by_id.get(param_id)
        if param is None:
            return
        key = f"c:{int(param_id)}"
        if key in seen_chips:
            return
        seen_chips.add(key)
        selected_series.append({
            "room_id": None,
            "parameter_id": int(param_id),
            "room_name": "",
            "parameter_name": param.name,
            "unit": param.unit or "",
            "key": key,
            "enabled": enabled,
            "calculated": True,
        })

    for (room_id, param_id), enabled in series_entries:
        add_pair_chip(room_id, param_id, enabled)
    for room_id, param_id in requested_pairs:
        add_pair_chip(room_id, param_id, True)
    for param_id in calculated_series_ids:
        add_calculated_chip(param_id, True)

    def _series_name(room_id, parameter_id):
        if room_id == "x":
            return f"x/{parameter_by_id[parameter_id].name}"
        return f"{room_by_id[room_id].name}/{parameter_by_id[parameter_id].name}"

    selected_diffs = [
        {
            "key": encode_diff_entry(node, True),
            "label": formula_source(node, _series_name),
            "enabled": enabled,
        }
        for node, enabled in diff_entries
    ]
    query_pairs = list(series_pairs)
    seen_pairs = set(series_pairs)
    event_room_ids = set(pair_room_ids)
    for node in difference_specs:
        for term in iter_series(node):
            if term[0] == "x":
                continue
            event_room_ids.add(term[0])
            if term[1] in calculated_ids:
                continue
            if term not in seen_pairs:
                seen_pairs.add(term)
                query_pairs.append(term)

    compute_error = None
    unit_notice = None
    fig_html = None
    compare_figure = None
    stats_rows = []
    series_count = 0
    sample_count = 0
    event_count = 0
    dual_axis = False
    should_compute = has_query_selection and n_series_selected >= 1

    if should_compute and n_series_selected > MAX_SERIES:
        compute_error = (
            f"That selection has {n_series_selected} series with data "
            f"(limit is {MAX_SERIES}). Series with no measurements in this "
            "period are not counted."
        )
        should_compute = False
    elif has_query_selection and n_series_selected == 0 and not requested_pairs and not calculated_series_ids and (series_entries or diff_entries):
        compute_error = "Every series and calculation is disabled."
    elif has_query_selection and n_series_selected == 0 and (requested_pairs or calculated_series_ids):
        compute_error = "None of the selected series have measurements in this period."
        should_compute = False
    elif has_query_selection and n_series_selected == 0:
        compute_error = "Add a series or a calculation."

    response_format = (request.GET.get("format") or "").strip().lower()
    # The page itself stays light. The chart is fetched as JSON, the same way
    # a parameter page loads its graph.
    if should_compute and response_format not in ("json", "csv"):
        should_compute = False

    resampled = None
    units_by_label = {}
    color_by_label = {}
    sample_average_by_label = {}
    dash_labels = set()

    from dashboard.bin_cache import ChartSpan

    clock = ChartSpan("compare")
    clock.meta["interval"] = interval_minutes
    clock.meta["series"] = n_series_selected
    clock.note_pairs(
        list(series_pairs) + [f"calc:{int(param_id)}" for param_id in calculated_series_ids]
    )

    if should_compute:
        from dashboard.parameter_formula import (
            FormulaError,
            formula_catalog,
            load_keyed_with_calculations,
        )

        catalog_rooms, catalog_parameters, formulas, formula_groups = formula_catalog(rooms, parameters)
        needed_calculated = list(calculated_series_ids)
        for node in difference_specs:
            for term in iter_series(node):
                if term[0] == "x":
                    continue
                param_id = term[1]
                if param_id in calculated_ids and param_id not in needed_calculated:
                    needed_calculated.append(param_id)
        raw_mode = is_raw_interval(interval_minutes)
        started = time.perf_counter()
        try:
            keyed, recorded_mean, calculated_map = load_keyed_with_calculations(
                query_pairs,
                needed_calculated,
                start_date,
                end_date,
                interval_minutes,
                fill_method=fill_method,
                spike_factor=spike_factor,
                spike_ceiling=spike_ceiling,
                rooms=catalog_rooms,
                parameters=catalog_parameters,
                formulas=formulas,
                groups=formula_groups,
                tolerance="2min" if raw_mode else None,
            )
        except FormulaError as exc:
            compute_error = str(exc)
            clock.add("load", started)
        else:
            clock.add("load", started)
            started = time.perf_counter()
            if keyed is None:
                keyed = pd.DataFrame()
            elif not keyed.empty:
                keyed = keyed.dropna(axis=1, how="all")
            display = pd.DataFrame()
            used_labels = set()
            for room_id, param_id in series_pairs:
                key = pair_key(room_id, param_id)
                if key not in keyed.columns:
                    continue
                label = make_series_label(
                    room_by_id[room_id].name,
                    parameter_by_id[param_id].name,
                    include_room=include_room,
                    include_parameter=include_parameter,
                )
                if label in used_labels:
                    label = f"{label} ({key})"
                used_labels.add(label)
                display[label] = keyed[key]
                units_by_label[label] = parameter_by_id[param_id].unit or ""
                from dashboard.chart_colors import pick_series_color

                prefer = "parameter" if include_parameter and not include_room else "room"
                chosen = pick_series_color(
                    room_by_id[room_id].color,
                    parameter_by_id[param_id].color,
                    prefer=prefer,
                )
                if chosen:
                    color_by_label[label] = chosen
                if key in recorded_mean:
                    sample_average_by_label[label] = recorded_mean[key]

            for param_id in calculated_series_ids:
                series = calculated_map.get(param_id)
                if series is None or series.dropna().empty:
                    continue
                label = parameter_by_id[param_id].name
                if label in used_labels:
                    label = f"{label} (calculated)"
                used_labels.add(label)
                values = series.dropna()
                if display.empty:
                    display = pd.DataFrame({label: values})
                    display.index.name = "timestamp"
                else:
                    display = display.join(values.rename(label), how="outer")
                units_by_label[label] = parameter_by_id[param_id].unit or ""
                from dashboard.chart_colors import pick_series_color

                chosen = pick_series_color("", parameter_by_id[param_id].color, prefer="parameter")
                if chosen:
                    color_by_label[label] = chosen
                dash_labels.add(label)
                formula_mean = series.dropna().mean()
                if pd.notna(formula_mean):
                    sample_average_by_label[label] = float(formula_mean)

            def has_term(term, _keyed=keyed, _calc=calculated_map):
                room_id, param_id = term
                if room_id == "x":
                    return False
                if param_id in calculated_ids:
                    series = _calc.get(param_id)
                    return series is not None and not series.dropna().empty
                return pair_key(room_id, param_id) in _keyed.columns

            def get_series(room_id, parameter_id, _keyed=keyed, _calc=calculated_map):
                if room_id == "x":
                    return pd.Series(dtype="float64")
                if parameter_id in calculated_ids:
                    series = _calc.get(parameter_id)
                    return series if series is not None else pd.Series(dtype="float64")
                key = pair_key(room_id, parameter_id)
                if key not in _keyed.columns:
                    return pd.Series(dtype="float64")
                return _keyed[key]

            missing_diffs = []
            for node in difference_specs:
                series_terms = list(iter_series(node))
                label = formula_source(node, _series_name)
                if not series_terms or any(not has_term(term) for term in series_terms):
                    missing_diffs.append(label)
                    continue

                series = evaluate_formula(
                    node,
                    get_series,
                    tolerance="2min" if raw_mode else None,
                )
                if series.dropna().empty:
                    missing_diffs.append(label)
                    continue
                if label in used_labels:
                    label = f"{label} ({encode_diff_entry(node)})"
                used_labels.add(label)
                display = display.reindex(display.index.union(series.index))
                display[label] = series.reindex(display.index)
                units_by_label[label] = formula_unit_of(
                    node,
                    lambda room_id, parameter_id: parameter_by_id[parameter_id].unit or "",
                ) or ""
                dash_labels.add(label)
                formula_mean = series.dropna().mean()
                if pd.notna(formula_mean):
                    sample_average_by_label[label] = float(formula_mean)

            display = display.dropna(axis=1, how="all")
            if missing_diffs:
                note = "No overlapping samples for " + "; ".join(missing_diffs) + "."
                unit_notice = f"{unit_notice} {note}".strip() if unit_notice else note
            resampled = display
            series_count = len(resampled.columns)
            sample_count = int(len(resampled))
            if series_count < 1 and compute_error is None:
                compute_error = "No series have data in this period."
            clock.add("assemble", started)

    if resampled is not None and not resampled.empty and compute_error is None:
        unique_units = []
        for col in resampled.columns:
            unit = units_by_label.get(str(col), "") or ""
            if unit not in unique_units:
                unique_units.append(unit)
        if normalize == "off" and len(unique_units) >= 3:
            mixed = (
                "Three or more units share one axis. Switch to Min-max or "
                "Z-score to compare shapes across different scales."
            )
            unit_notice = f"{unit_notice} {mixed}".strip() if unit_notice else mixed
        _, _, dual_axis = unit_axis_map(
            {str(col): units_by_label.get(str(col), "") for col in resampled.columns},
            normalize,
        )
        stats_rows = series_stats(resampled)
        for row in stats_rows:
            row["unit"] = units_by_label.get(row["label"], "") or ""
            row["average"] = sample_average_by_label.get(row["label"], row["mean"])

        if request.GET.get("format") == "csv":
            clock.emit()
            return compare_csv_response(
                resampled,
                compare_csv_filename(normalize, interval_minutes),
            )

        events_payload = []
        event_qs = chart_event_queryset(
            request, start_date, end_date, room_ids=event_room_ids
        )
        for event in event_qs[:MAX_EVENTS]:
            event_ts = event.timestamp
            if timezone.is_aware(event_ts):
                event_ts = timezone.localtime(event_ts).replace(tzinfo=None)
            events_payload.append(
                {
                    "timestamp": event_ts,
                    "title": event.title,
                    "color": event.color or "#10b981",
                }
            )
        event_count = len(events_payload)

        raw_mode = is_raw_interval(interval_minutes)
        started = time.perf_counter()
        if raw_mode:
            plotted = normalize_frame(resampled, normalize)
            raw_plot = resampled
            sample_count = int(resampled.notna().sum().sum())
        else:
            plotted = downsample_frame(normalize_frame(resampled, normalize))
            raw_plot = downsample_frame(resampled)

        if include_room and include_parameter:
            title = "Charts"
        elif include_room and pair_parameters:
            title = pair_parameters[0].name
        elif include_parameter and pair_rooms:
            title = pair_rooms[0].name
        else:
            title = "Charts"
        if raw_mode:
            title = f"{title} (all recorded values)"

        fig = build_compare_figure(
            plotted,
            raw=raw_plot,
            units_by_label=units_by_label,
            mode=normalize,
            events=events_payload,
            title=title,
            individual_timeline=raw_mode,
            dash_labels=dash_labels,
            color_by_label=color_by_label,
        )
        fig = apply_dark_theme(fig, animate=False)
        # Theme helper is tuned for single-series room charts: restore overlay
        # line width and leave room for a second Y-axis / event labels.
        for trace in fig.data:
            if getattr(trace, "type", None) in ("scatter", "scattergl"):
                color = None
                dash = None
                if getattr(trace, "line", None) is not None:
                    color = getattr(trace.line, "color", None)
                    dash = getattr(trace.line, "dash", None)
                line = {"width": 2.4}
                if color:
                    line["color"] = color
                if dash and dash != "solid":
                    line["dash"] = dash
                trace.update(line=line)
        top, height = compare_chrome([getattr(trace, "name", "") for trace in fig.data])
        fig.update_layout(
            height=height,
            margin=dict(l=60, r=70 if dual_axis else 40, t=top, b=50),
            title=dict(
                x=0,
                xanchor="left",
                xref="container",
                y=1,
                yanchor="top",
                yref="container",
                pad=dict(t=8, l=4, b=0),
            ),
        )
        fig_html = None
        compare_figure = fig
        clock.add("figure", started)

    if response_format == "csv":
        clock.emit()
        return compare_csv_response(
            resampled,
            compare_csv_filename(normalize, interval_minutes),
        )

    period_label = "all data" if all_data else None
    if load_chart_range_mode(request) == "live" and start_date and not all_data:
        period_label = f"{timezone.localtime(start_date).strftime('%d %b %Y %H:%M')} – now"
    elif not period_label and start_date and end_date:
        period_label = (
            f"{timezone.localtime(start_date).strftime('%d %b %Y %H:%M')} – "
            f"{timezone.localtime(end_date).strftime('%d %b %Y %H:%M')}"
        )

    if response_format == "json":
        from django.core.serializers.json import DjangoJSONEncoder
        from django.http import HttpResponse
        import plotly.io as pio

        started = time.perf_counter()
        meta = {
            "error": compute_error,
            "notice": unit_notice,
            "series_count": series_count,
            "sample_count": sample_count,
            "sample_label": "points" if is_raw_interval(interval_minutes) else "bins",
            "period_label": period_label,
            "normalize": normalize,
            "dual_axis": dual_axis,
            "event_count": event_count,
            "stats": stats_rows,
        }
        if compare_figure is None:
            payload = json.dumps({"data": [], "layout": {}, "meta": meta}, cls=DjangoJSONEncoder)
        else:
            body = pio.to_json(compare_figure, validate=False, engine="json").rstrip()
            meta_json = json.dumps(meta, cls=DjangoJSONEncoder)
            if not body.endswith("}"):
                body = json.dumps(json.loads(body))
            payload = body[:-1] + ',"meta":' + meta_json + "}"
        clock.add("json", started)
        clock.meta["rows"] = sample_count
        clock.meta["bytes"] = len(payload)
        clock.emit()
        return HttpResponse(payload, content_type="application/json")

    groups_payload = [
        {
            "id": group.id,
            "name": group.name,
            "room_ids": [room.id for room in sorted(group.rooms.all(), key=lambda room: (room.order, room.name))],
        }
        for group in groups
    ]

    context = {
        "rooms": rooms,
        "parameters": parameters,
        "groups": groups,
        "groups_json": json.dumps(groups_payload),
        "selected_room_ids": set(selected_room_ids),
        "selected_parameter_ids": set(selected_parameter_ids),
        "selected_series": selected_series,
        "selected_diffs": selected_diffs,
        "normalize": normalize,
        "start": start_date,
        "end": end_date,
        "all_data": all_data,
        "interval": interval_minutes,
        "fill_method": fill_method,
        "spike_factor": spike_factor,
        "spike_ceiling": format_spike_ceiling(spike_ceiling),
        "fig": fig_html,
        "stats_rows": stats_rows,
        "compute_error": compute_error,
        "unit_notice": unit_notice,
        "has_query_selection": has_query_selection,
        "series_count": series_count,
        "sample_count": sample_count,
        "sample_label": "points" if is_raw_interval(interval_minutes) else "bins",
        "event_count": event_count,
        "dual_axis": dual_axis,
        "period_label": period_label,
        "n_series_selected": n_series_selected,
        "max_series": MAX_SERIES,
        "templates": list_templates(request.session, TEMPLATE_KEY),
        "active_template": active_template_name(request, ACTIVE_TEMPLATE_KEY),
        "show_events": show_events,
        "show_all_events": show_all_events,
        "chart_range_mode": load_chart_range_mode(request),
        "formula_catalog": {
            "rooms": [{"id": room.id, "name": room.name} for room in rooms],
            "parameters": [{"id": param.id, "name": param.name} for param in parameters],
            "groups": [
                {
                    "name": group.name,
                    "room_ids": [
                        room.id
                        for room in sorted(group.rooms.all(), key=lambda room: (room.order, room.name))
                    ],
                }
                for group in groups
            ],
        },
        "active_quick": active_quick_key(
            start_date, end_date, all_data, live=load_chart_range_mode(request) == "live"
        ),
    }
    clock.emit()
    from dashboard.request_timing import tick

    with tick("render"):
        return render(request, "dashboard/compare.html", context)
