from dashboard.request_timing import tick
from django.core.cache import cache
from django.shortcuts import render
import contextvars
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import pandas as pd
from measurements.models import Measurement
from parameters.models import Parameter
from sensors.models import Sensor
from rooms.models import Room
from django.db.models import Max

from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from datetime import timedelta

from django.shortcuts import render, get_object_or_404
from django.utils import timezone
import plotly.express as px
import pandas as pd
from datetime import datetime

import pandas as pd
from django.http import HttpResponse
from django.utils import timezone
from datetime import datetime
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from datetime import datetime, timedelta
import pandas as pd
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from datetime import datetime, timedelta
import pandas as pd
from django.http import JsonResponse

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from rooms.models import Room, Event, RoomGroup
from dashboard.chart_range import (
    active_quick_key,
    load_chart_range_from_session,
    load_chart_range_mode,
    parse_chart_datetime,
    resolve_chart_range,
    save_chart_range_mode,
    save_chart_range_to_session,
)

def room_live_data(request, room_id):
    room = get_object_or_404(Room, id=room_id)
    
    # Latest measurements for this room
    from measurements.models import Measurement
    latest_measurements = Measurement.objects.filter(
        sensor__room=room
    ).select_related('parameter', 'sensor').order_by('-timestamp')[:10]

    data = {
        'room_id': room.id,
        'room_name': room.name,
        'measurements': []
    }

    for m in latest_measurements:
        data['measurements'].append({
            'parameter': m.parameter.name,
            'value': float(m.value),
            'unit': m.parameter.unit or '',
            'time': m.timestamp.strftime("%H:%M:%S")
        })

    return JsonResponse(data)
    
def latest_measurements_api(request):
    from measurements.models import Measurement
    latest = Measurement.objects.select_related('sensor__room', 'parameter')\
        .order_by('-timestamp')[:20]

    ticker = []
    for m in latest:
        ticker.append({
            'room': m.sensor.room.name,
            'parameter': m.parameter.name,
            'value': float(m.value),
            'unit': m.parameter.unit or '',
            'time': m.timestamp.strftime("%H:%M:%S")
        })

    return JsonResponse({'ticker': ticker})
    
def apply_dark_theme(fig, animate=True):
    """Dark theme + neon effects with safety for different graph types"""
    
    # Base dark theme (works for all graph types)
    fig.update_layout(
        template="plotly_dark",
        plot_bgcolor='rgba(15, 23, 42, 0.75)',
        paper_bgcolor='rgba(15, 23, 42, 0.0)',
        font=dict(color='#e2e8f0', size=13),
        title_font=dict(size=20, color='#e2e8f0'),
        margin=dict(l=50, r=30, t=70, b=60),
        
        legend=dict(
            bgcolor='rgba(15, 23, 42, 0.9)',
            bordercolor='rgba(59, 130, 246, 0.4)',
            font=dict(color='#e2e8f0')
        ),
        
        hoverlabel=dict(
            bgcolor='rgba(15, 23, 42, 0.95)',
            bordercolor='#3b82f6',
            font_size=13
        )
    )

    # Neon + animations only for line/scatter graphs (not for imshow/heatmap)
    if hasattr(fig, 'data') and len(fig.data) > 0 and fig.data[0].type in ['scatter', 'scattergl']:
        from dashboard.chart_colors import preserve_line_style

        for trace in fig.data:
            trace.update(
                line=preserve_line_style(trace),
                marker=dict(size=5)
            )
        
        if animate:
            fig.update_layout(
                transition=dict(duration=800, easing='cubic-in-out')
            )

    # Special handling for heatmap / imshow (correlation)
    if fig.data and fig.data[0].type == 'heatmap':
        fig.update_traces(
            hovertemplate='%{y}<br>%{x}<br>Value: %{z:.2f}<extra></extra>'
        )

    return fig
    
def export_room_csv(request, room_id):
    from django.utils.dateparse import parse_datetime

    room = get_object_or_404(Room, id=room_id)

    # Date range: room_detail form sends start/end (datetime-local);
    # older clients may still send start_date/end_date (date-only).
    all_data = request.GET.get('all') == 'true'
    if all_data:
        start_date = None
        end_date = timezone.now()
    else:
        start_date_str = request.GET.get('start') or request.GET.get('start_date')
        end_date_str = request.GET.get('end') or request.GET.get('end_date')
        if start_date_str and end_date_str:
            try:
                start_date = parse_datetime(start_date_str)
                if start_date is None:
                    start_date = datetime.strptime(start_date_str[:10], '%Y-%m-%d')
                end_date = parse_datetime(end_date_str)
                if end_date is None:
                    end_date = datetime.strptime(end_date_str[:10], '%Y-%m-%d').replace(
                        hour=23, minute=59, second=59
                    )
                if timezone.is_naive(start_date):
                    start_date = timezone.make_aware(start_date)
                if timezone.is_naive(end_date):
                    end_date = timezone.make_aware(end_date)
            except (ValueError, TypeError):
                start_date = timezone.now() - timedelta(days=7)
                end_date = timezone.now()
        else:
            start_date = timezone.now() - timedelta(days=7)
            end_date = timezone.now()

    interval_minutes = int(request.GET.get('interval', DEFAULT_RESAMPLE_MINUTES) or DEFAULT_RESAMPLE_MINUTES)
    fill_method = request.GET.get('fill_method') or request.GET.get('fill', 'ffill')
    # Prefer new spike_factor; fall back to legacy ignore_spikes
    if 'spike_factor' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('spike_factor'))
    else:
        spike_factor = parse_spike_factor(request.GET.get('ignore_spikes'), default=0.0)
    spike_ceiling = remember_spike_ceiling(request)

    resampled = _chart_resampled(
        room,
        None,
        start_date,
        end_date,
        all_data,
        interval_minutes,
        fill_method,
        spike_factor,
        spike_ceiling,
    )
    if resampled is None or resampled.empty:
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{room.name}_no_data.csv"'
        return response

    resampled = resampled.reset_index()
    if 'timestamp' in resampled.columns:
        resampled['timestamp'] = pd.to_datetime(resampled['timestamp']).dt.strftime('%Y-%m-%d %H:%M:%S')

    safe_name = "".join(c if c.isalnum() or c in ('-', '_') else '_' for c in room.name.replace(' ', '_'))
    filename = f"{safe_name}_measurements_{interval_file_label(interval_minutes)}.csv"

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    resampled.to_csv(response, index=False, encoding='utf-8')
    return response
    
from django.shortcuts import render, get_object_or_404
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import pandas as pd
from datetime import datetime, timedelta
from django.utils import timezone

from django.shortcuts import render, get_object_or_404
from .models import Dashboard, DashboardWidget
from django.views.decorators.cache import cache_page

def custom_dashboard(request, dashboard_id):
    dashboard = get_object_or_404(Dashboard, id=dashboard_id)
    if not dashboard:
        dashboard = Dashboard.objects.create(name="My dashboard", is_default=True)

    widgets = dashboard.widgets.all().order_by('row', 'column')


    context = {
        'dashboard': dashboard,
        'widgets': widgets,
    }
    return render(request, 'dashboard/custom_dashboard.html', context)
    
#@cache_page(60)
def monitor(request):
    from dashboard.chart_colors import PALETTE, normalize_color
    from dashboard.series_selection import FormulaError, formula_ast_json, normalize_group_rows, parse_formula_text
    from sensors.models import MqttSubscription
    

    with tick("models"):
        parameters = list(Parameter.objects.all())
        rooms = list(Room.objects.all().order_by("order", "name"))

    with tick("catalogs"):
        catalog_rooms = [(room.id, room.name) for room in rooms]
        catalog_parameters = [(param.id, param.name) for param in parameters]
        catalog_groups = normalize_group_rows(
            RoomGroup.objects.prefetch_related("rooms").order_by("name")
        )

    with tick("payload_parameters"):
        payload_parameters =  cache.get('live_monitor_param_payload', [])
        if payload_parameters == []:
            for param in parameters:
                ast = None
                if (param.formula or "").strip():
                    try:
                        ast = formula_ast_json(parse_formula_text(
                            param.formula, catalog_rooms, catalog_parameters, catalog_groups
                        ))
                    except FormulaError:
                        ast = None
                live_rooms = []
                if not param.is_calculated:
                    live_rooms = [int(room_id) for room_id in (param.live_rooms() or []) if room_id]
                payload_parameters.append({
                    "id": param.id,
                    "name": param.name,
                    "identifier": param.identifier,
                    "unit": param.unit or "",
                    "decimals": int(param.format_decimals or 0),
                    "color": normalize_color(param.color),
                    "formula": bool((param.formula or "").strip()),
                    "roomBound": bool(param.is_room_bound),
                    "global": bool(param.is_calculated and not param.is_room_bound),
                    "ast": ast,
                    "liveRooms": live_rooms,
                })
            
            cache.set('live_monitor_param_payload', payload_parameters, 3600)

    with tick("payload_rooms"):
        payload_rooms = [
            {"id": room.id, "name": room.name, "color": normalize_color(room.color)}
            for room in rooms
        ]

    with tick("payload_topics"):
        payload_topics = []
        for topic in MqttSubscription.objects.select_related("sensor", "sensor__room"):
            if topic.sensor_id is None or topic.sensor.room_id is None:
                continue
            payload_topics.append({
                "topic": topic.topic,
                "roomId": topic.sensor.room_id,
                "sensorId": topic.sensor_id,
            })
    pane = request.GET.get("pane")
    if pane not in ("chart", "table"):
        pane = ""
    context = {
        "monitor_catalog": {
            "rooms": payload_rooms,
            "parameters": payload_parameters,
            "topics": payload_topics,
            "palette": list(PALETTE),
            "groups": [
                {"id": index, "name": name, "roomIds": list(room_ids)}
                for index, (name, room_ids) in enumerate(catalog_groups)
            ],
        },
        "pane": pane,
    }
    return render(request, "dashboard/monitor.html", context)


def room_detail(request, room_id):
    from django.utils.dateparse import parse_datetime
    room = get_object_or_404(Room, id=room_id)
   
    view_type = request.GET.get('view', 'trend')
    start_date, end_date, all_data = resolve_chart_range(request)
    context_start = start_date.strftime('%Y-%m-%d') if start_date else ''
    context_end = end_date.strftime('%Y-%m-%d') if end_date else ''
    
    # Latest measurements for the top card

    context = {
        'room': room,
        'start_date': context_start,
        'end_date': context_end,
        'view_type': view_type,
        'all_data': all_data,
        'chart_range_mode': load_chart_range_mode(request),
        'start': start_date,
        'end': end_date,
        'active_quick': active_quick_key(
            start_date, end_date, all_data, live=load_chart_range_mode(request) == 'live'
        ),
        'show_events': want_chart_events(request),
        'show_all_events': want_all_chart_events(request),
    }

    interval_minutes = int(request.GET.get('interval', request.session.get('resample_interval', DEFAULT_RESAMPLE_MINUTES)))
    fill_method = request.GET.get('fill_method', request.session.get('resample_fill_method', 'ffill'))
    if 'spike_factor' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('spike_factor'))
    elif 'ignore_spikes' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('ignore_spikes'), default=0.0)
    else:
        spike_factor = parse_spike_factor(request.session.get('spike_factor'), default=0.0)
        if spike_factor == 0.0 and request.session.get('ignore_spikes'):
            spike_factor = 2.5

    request.session['resample_interval'] = interval_minutes
    request.session['resample_fill_method'] = fill_method
    request.session['spike_factor'] = spike_factor
    spike_ceiling = remember_spike_ceiling(request)

    context['interval'] = interval_minutes
    context['fill_method'] = fill_method
    context['spike_factor'] = spike_factor
    context['spike_ceiling'] = format_spike_ceiling(spike_ceiling)
    context['ignore_spikes'] = spike_factor > 0  # backward compat for templates

    """
    # === Measurements for graphs ===
    qs = Measurement.objects.filter(sensor__room=room)
    if not all_data and start_date:
        qs = qs.filter(timestamp__gte=start_date, timestamp__lte=end_date)

    measurements = qs.select_related('parameter').order_by('timestamp')

    if not measurements.exists():
        context['no_data'] = True
        return render(request, 'dashboard/room_detail.html', context)

    # Prepare DataFrame
    df = pd.DataFrame(list(measurements.values('timestamp', 'value', 'parameter__name')))
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df = df.rename(columns={'parameter__name': 'parameter'})

    # === Save / read resampling settings from session ===
    if request.method == 'GET':
        # If user sends new values → save to session
        if 'interval' in request.GET:
            request.session['resample_interval'] = int(request.GET.get('interval'))
        if 'fill_method' in request.GET:
            request.session['resample_fill_method'] = request.GET.get('fill_method')

    # Resampling parameters
    interval_minutes = int(request.GET.get('interval', request.session.get('resample_interval', DEFAULT_RESAMPLE_MINUTES)))
    fill_method = request.GET.get('fill_method', request.session.get('resample_fill_method', 'ffill'))
    if 'ignore_spikes' in request.GET:
        ignore_spikes = parse_bool_flag(request.GET.get('ignore_spikes'), default=False)
    else:
        ignore_spikes = bool(request.session.get('ignore_spikes', False))

    # Save to session
    request.session['resample_interval'] = interval_minutes
    request.session['resample_fill_method'] = fill_method
    request.session['ignore_spikes'] = ignore_spikes

    context['interval'] = interval_minutes
    context['fill_method'] = fill_method
    context['ignore_spikes'] = ignore_spikes
    
    # === Main logic by view_type ===
    if view_type == 'trend':
        resampled = resample_measurements(
            df, interval_minutes, fill_method, ignore_spikes, spike_ceiling=spike_ceiling
        )
        if not resampled.empty:
            fig = px.line(resampled, x=resampled.index, y=resampled.columns,
                         title=f'Time trend - {room.name}',
                         height=700)
            fig = apply_dark_theme(fig)

            for trace in fig.data:
                if trace.name.lower() not in ['pm10', 'pm1', 'pm2.5']:
                    trace.visible = 'legendonly'
        
            events = Event.objects.filter(
                rooms=room,
                timestamp__gte=start_date,
                timestamp__lte=end_date
            ).distinct() if context.get('show_events', True) else []


            for event in events:
                event_ts = timezone.localtime(event.timestamp).replace(tzinfo=None)
                
                fig.add_vline(
                    x=event_ts,
                    line_width=2.5,
                    line_dash="dashdot",
                    line_color=event.color,
                )
                
                fig.add_annotation(
                    x=event_ts,
                    yref="paper",
                    y=1.06,
                    text=event.title,
                    showarrow=False,
                    xanchor="center",
                    yanchor="bottom",
                    font=dict(size=13, color=event.color),
                    bgcolor="rgba(15, 23, 42, 0.92)",
                    bordercolor=event.color,
                    borderwidth=1,
                    borderpad=4,
                )

            context['fig'] = fig.to_html(full_html=False, include_plotlyjs='cdn')

    elif view_type == 'correlation':
        resampled = resample_measurements(
            df, interval_minutes, fill_method, ignore_spikes, spike_ceiling=spike_ceiling
        )
        
        if resampled.empty or len(resampled.columns) < 2:
            context['no_data'] = True
        else:
            corr_matrix = resampled.corr().round(2)
            
            fig = px.imshow(
                corr_matrix,
                text_auto=True,
                aspect="auto",
                color_continuous_scale='RdBu_r',
                title=f'Parameter correlation - {room.name} (interval: {interval_minutes} min)'
            )
            fig.update_layout(height=650)
            fig = apply_dark_theme(fig)
            context['fig'] = fig.to_html(full_html=False, include_plotlyjs='cdn')

    elif view_type == 'hourly':
        df['hour'] = df['timestamp'].dt.hour
        hourly = df.groupby(['hour', 'parameter'])['value'].mean().reset_index()
        fig = px.line(hourly, x='hour', y='value', color='parameter',
                     title='Daily pattern (average by hour)', markers=True)
        fig.update_layout(xaxis=dict(tickmode='linear', dtick=1))
        fig = apply_dark_theme(fig)
        context['fig'] = fig.to_html(full_html=False, include_plotlyjs='cdn')

    elif view_type == 'weekly':
        df['dayofweek'] = df['timestamp'].dt.day_name()
        df['weekday'] = df['timestamp'].dt.weekday
       
        # Weekly line chart
        weekly = df.groupby(['weekday', 'dayofweek', 'parameter'])['value'].mean().reset_index()
        fig_weekly = px.line(weekly, x='dayofweek', y='value', color='parameter',
                            title='Weekly pattern (line)',
                            category_orders={"dayofweek": ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"]})
        context['fig_weekly'] = fig_weekly.to_html(full_html=False, include_plotlyjs='cdn')

        # Weekly heatmap
        heatmap_data = df.groupby(['dayofweek', 'parameter'])['value'].mean().unstack()
        day_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        heatmap_data = heatmap_data.reindex(day_order)
       
        fig_heatmap = px.imshow(
            heatmap_data.T,
            text_auto=True,
            aspect="auto",
            color_continuous_scale='RdYlGn_r',
            title='Weekly heatmap pattern (average values)'
        )
        fig_heatmap.update_layout(height=600)
        context['fig_heatmap'] = fig_heatmap.to_html(full_html=False, include_plotlyjs='cdn')
    """
    
    fig = px.line([],
                 title=f'Time trend - {room.name}',
                 height=700)
    fig = apply_dark_theme(fig)
    context["fig"] = fig
    return render(request, 'dashboard/room_detail.html', context)

def pressure_calibration_view(request):
    """Page for pressure sensor calibration (compare 2 sensors + MQTT offset)."""
    pressure_param = Parameter.objects.filter(id=11).first()

    sensors = Sensor.objects.filter(
        parameter=pressure_param
    ).select_related('room') if pressure_param else Sensor.objects.none()

    context = {
        'sensors': sensors,
        'pressure_parameter': pressure_param,
    }
    return render(request, 'dashboard/pressure_calibration_v2.html', context)
    
import json
from pathlib import Path
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import get_object_or_404
@require_POST
@csrf_exempt
def set_pressure_offset_api(request):
    """
    Update pressure_offsets in offsets.json.
    Newly measured delta is ADDED to the existing offset in the JSON,
    because the sensor already publishes the value WITH the current offset applied.
    """
    try:
        payload = json.loads(request.body)
        sensor_id = int(payload.get("sensor_id"))
        delta = float(payload.get("offset"))          # this is avgDelta from calibration (ref - cal)
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({"success": False, "error": "Invalid input"}, status=400)

    # Find sensor
    try:
        from sensors.models import Sensor
        sensor = get_object_or_404(Sensor, id=sensor_id)
    except Exception:
        from django.apps import apps
        Sensor = apps.get_model('sensors', 'Sensor')
        sensor = get_object_or_404(Sensor, id=sensor_id)

    room = sensor.room

    # Key in JSON file
    key = room.name.lower()
    key = (key.replace("č", "c")
              .replace("š", "s")
              .replace("ž", "z")
              .replace("ć", "c")
              .replace(" ", "_")
              .replace("đ", "d"))

    offsets_path = Path(settings.BASE_DIR) / "static" / "offsets.json"
    if not offsets_path.exists():
        return JsonResponse({"success": False, "error": f"offsets.json not found: {offsets_path}"}, status=500)

    with open(offsets_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    if "pressure_offsets" not in config:
        config["pressure_offsets"] = {}

    current_offset = config["pressure_offsets"].get(key, 0.0)

    # === KEY: add existing offset + newly measured delta ===
    new_total_offset = current_offset + delta

    config["pressure_offsets"][key] = round(new_total_offset, 2)

    with open(offsets_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)

    return JsonResponse({
        "success": True,
        "room": room.name,
        "json_key": key,
        "previous_total_offset": round(current_offset, 2),
        "delta_applied": round(delta, 2),
        "new_total_offset": round(new_total_offset, 2),
        "message": f"For '{key}': {current_offset:.2f} + {delta:.2f} = {new_total_offset:.2f} Pa"
    })
    
    
import pandas as pd
from django.utils import timezone


# Charts open at 1 minute until the user picks another interval.
DEFAULT_RESAMPLE_MINUTES = 1


def is_raw_interval(interval_minutes):
    """Interval 0 plots every recorded sample, with no time binning."""
    try:
        return int(interval_minutes) <= 0
    except (TypeError, ValueError):
        return False


def parse_interval_minutes(value, default=15):
    """Parse a resampling interval in minutes.

    0 means every recorded value (no resampling). Empty or invalid input
    falls back to ``default``. A numeric 0 must not be treated as missing.
    """
    if value is None or value == "":
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def interval_file_label(interval_minutes):
    """Filename fragment for a resampling interval."""
    if is_raw_interval(interval_minutes):
        return "all_points"
    return f"{int(interval_minutes)}min"


def apply_fill(resampled, fill_method):
    """Fill missing bins. ``ffill`` does not invent values before the first sample."""
    if resampled is None or getattr(resampled, "empty", True):
        return resampled
    if fill_method == "ffill":
        return resampled.ffill()
    if fill_method == "bfill":
        return resampled.bfill()
    if fill_method == "interpolate":
        return resampled.interpolate(method="linear")
    if fill_method == "zero":
        return resampled.fillna(0)
    return resampled


def resample_measurements(df, interval_minutes=15, fill_method='ffill', ignore_spikes=False, spike_factor=None, spike_ceiling=None):
    """Resample measurements and optionally remove outliers using IQR method.

    interval_minutes: bin size. 0 (or negative) skips resampling and returns
    every recorded timestamp. Duplicate timestamps for the same series are
    averaged. Missing bins are not filled in that mode.

    spike_factor: IQR multiplier for outlier bounds. Higher = milder filtering.
      0 or None + ignore_spikes=False => no filtering
      Typical values: 3.5 (mild), 2.5 (medium), 1.5 (aggressive)
    ignore_spikes: legacy bool; if True and spike_factor is None, uses 2.5
    spike_ceiling: fixed upper limit. Values above it are clipped, including
      spikes that survive the IQR filter. 0 or None disables the cap.
    """
    if df.empty:
        return pd.DataFrame()

    df = df.copy()
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    if df['timestamp'].dt.tz is not None:
        df['timestamp'] = df['timestamp'].dt.tz_convert('Europe/Ljubljana').dt.tz_localize(None)
    df = df.set_index('timestamp')

    # Pivot. Same timestamp + series collapses to the mean (one sensor reading
    # per stamp stays as recorded).
    pivot = df.pivot_table(index=df.index, columns='parameter' if 'parameter' in df.columns else 'room',
                          values='value', aggfunc='mean')

    try:
        interval_minutes = int(interval_minutes)
    except (TypeError, ValueError):
        interval_minutes = DEFAULT_RESAMPLE_MINUTES

    if interval_minutes <= 0:
        resampled = pivot.sort_index()
    else:
        freq_map = {1: '1min', 5: '5min', 15: '15min', 60: 'h', 1440: 'D'}
        freq = freq_map.get(interval_minutes, '15min')
        resampled = pivot.resample(freq).mean()

    # Resolve spike_factor (IQR multiplier). Higher value = less aggressive filtering.
    if spike_factor is None:
        spike_factor = 2.5 if ignore_spikes else 0.0
    try:
        spike_factor = float(spike_factor)
    except (TypeError, ValueError):
        spike_factor = 0.0

    # Outlier removal via IQR method; extreme values replaced by rolling median
    if spike_factor > 0 and not resampled.empty:
        for col in resampled.columns:
            series = resampled[col]
            Q1 = series.quantile(0.25)
            Q3 = series.quantile(0.75)
            IQR = Q3 - Q1
            lower_bound = Q1 - spike_factor * IQR
            upper_bound = Q3 + spike_factor * IQR

            rolling_median = series.rolling(window=5, center=True, min_periods=1).median()
            resampled[col] = series.where((series >= lower_bound) & (series <= upper_bound), rolling_median)

    ceiling = parse_spike_ceiling(spike_ceiling)
    if ceiling > 0 and not resampled.empty:
        resampled = resampled.clip(upper=ceiling)

    # Fill missing bins only when the series was resampled. Raw mode keeps
    # gaps so the chart does not invent values between real samples.
    if interval_minutes > 0:
        resampled = apply_fill(resampled, fill_method)

    return resampled


def build_time_series_figure(frame, title, height=700, raw=False, color_by_name=None):
    """Line chart from a wide time-indexed frame.

    Raw mode plots each column on its own timestamps. A shared index would
    insert the other series' sample times as gaps and break the line.
    ``color_by_name`` overrides the automatic color only for named series.
    """
    import plotly.graph_objects as go

    from dashboard.chart_colors import normalize_color

    if frame is None or getattr(frame, "empty", True):
        fig = go.Figure()
        fig.update_layout(title=title, height=height)
        return fig

    colors = {
        str(name): normalize_color(color)
        for name, color in (color_by_name or {}).items()
        if normalize_color(color)
    }

    if raw:
        fig = go.Figure()
        for col in frame.columns:
            series = frame[col].dropna()
            if series.empty:
                continue
            line = dict(width=2.2)
            color = colors.get(str(col))
            if color:
                line["color"] = color
            fig.add_trace(go.Scattergl(
                x=list(series.index),
                y=[float(value) for value in series.to_numpy()],
                name=str(col),
                mode="lines",
                connectgaps=True,
                line=line,
            ))
        fig.update_layout(title=title, height=height, hovermode="x unified")
        return fig

    fig = px.line(frame, x=frame.index, y=frame.columns, title=title, height=height)
    for trace in fig.data:
        color = colors.get(str(trace.name or ""))
        if color:
            trace.update(line={"color": color})
    return fig


def _column_colors(columns, room, parameter):
    """Automatic colors stay when neither the room nor the parameter has one.

    A color is not reused. Several rooms of one parameter would otherwise
    all inherit that parameter color.
    """
    from dashboard.chart_colors import distinct_line_colors, pick_series_color

    rooms = {item.name: item for item in Room.objects.all()}
    parameters = {item.name: item for item in Parameter.objects.all()}
    labels = []
    preferred = []
    if columns is None:
        columns = []
    for col in columns:
        text = str(col)
        base = text.split(" (", 1)[0]
        if text in rooms or base in rooms:
            room_obj = rooms.get(text) or rooms.get(base)
            param_obj = parameter
            prefer = "room"
        elif text in parameters or base in parameters:
            room_obj = room
            param_obj = parameters.get(text) or parameters.get(base)
            prefer = "parameter"
        else:
            room_obj = room
            param_obj = parameter
            prefer = "room" if parameter is not None else "parameter"
        color = pick_series_color(
            getattr(room_obj, "color", "") if room_obj is not None else "",
            getattr(param_obj, "color", "") if param_obj is not None else "",
            prefer=prefer,
        )
        labels.append(text)
        preferred.append(color)
    return {
        label: color
        for label, color in zip(labels, distinct_line_colors(preferred))
        if color
    }

import plotly.graph_objects as go


def parse_bool_flag(value, default=False):
    """Parse common truthy/falsey query values (on/off, 1/0, true/false)."""
    if value is None:
        return default
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on', 'y')


def want_chart_events(request, default=True) -> bool:
    """Whether time-series charts should draw event markers.

    ``events`` in the query wins and is stored on the session, so room,
    parameter, and compare pages share the same on/off choice.
    """
    if request.GET.get("events") not in (None, ""):
        enabled = parse_bool_flag(request.GET.get("events"), default=default)
        request.session["show_events"] = enabled
        return enabled
    if "show_events" in request.session:
        return bool(request.session.get("show_events"))
    return default


def want_all_chart_events(request, default=False) -> bool:
    """Draw every event in the window, not only those linked to the chart.

    ``events_all`` in the query wins and is stored on the session.
    """
    if request.GET.get("events_all") not in (None, ""):
        enabled = parse_bool_flag(request.GET.get("events_all"), default=default)
        request.session["show_all_events"] = enabled
        return enabled
    if "show_all_events" in request.session:
        return bool(request.session.get("show_all_events"))
    return default


def chart_event_queryset(request, start, end, *, room=None, parameter=None, room_ids=None):
    """Events to draw. Empty when the events checkbox is off.

    Without ``events_all``, a room chart keeps events linked to that room and
    a parameter chart keeps events linked to that parameter. Compare passes
    the rooms on the chart. ``events_all`` drops both links, including events
    that have no room and no parameter.
    """
    show_all = want_all_chart_events(request)
    if not want_chart_events(request) or start is None or end is None:
        return Event.objects.none()
    qs = Event.objects.filter(timestamp__gte=start, timestamp__lte=end)
    if not show_all:
        if room is not None:
            qs = qs.filter(rooms=room)
        elif room_ids is not None:
            if not room_ids:
                return Event.objects.none()
            qs = qs.filter(rooms__in=list(room_ids))
        if parameter is not None:
            qs = qs.filter(parameters=parameter)
    return qs.distinct().order_by("timestamp")


def parse_spike_factor(value, default=0.0):
    """Parse spike_factor from query/session. Returns IQR multiplier (0 = off).

    Accepts numeric strings (e.g. '1.5', '2.5', '3.5') or legacy bool-like
    values (on/true => 2.5).
    """
    if value is None:
        return float(default)
    try:
        f = float(value)
        return f if f > 0 else 0.0
    except (TypeError, ValueError):
        if parse_bool_flag(value, default=False):
            return 2.5
        return 0.0


def parse_spike_ceiling(value, default=0.0):
    """Fixed upper limit for plotted values. 0 or blank means no cap."""
    if value is None or str(value).strip() == "":
        try:
            return float(default) if float(default) > 0 else 0.0
        except (TypeError, ValueError):
            return 0.0
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return 0.0
    if number != number or number == float("inf") or number <= 0:
        return 0.0
    return number


def remember_spike_ceiling(request) -> float:
    """Read the shared value cap and store it on the session."""
    if "spike_ceiling" in request.GET:
        ceiling = parse_spike_ceiling(request.GET.get("spike_ceiling"))
    else:
        ceiling = parse_spike_ceiling(request.session.get("spike_ceiling"))
    request.session["spike_ceiling"] = ceiling
    return ceiling


def format_spike_ceiling(value) -> str:
    """Empty string when the cap is off, so the input stays blank."""
    ceiling = parse_spike_ceiling(value)
    if ceiling <= 0:
        return ""
    return format(ceiling, ".12g")


_last_chart_pairs = contextvars.ContextVar("aqc_last_chart_pairs", default=())


def chart_data(request):
    from django.utils.dateparse import parse_datetime
    """Returns Plotly JSON for dynamic loading in JS."""
    room = None
    parameter = None

    room_id = request.GET.get('room_id')
    if room_id:
        room = get_object_or_404(Room, pk=room_id)

    parameter_id = request.GET.get('parameter_id')
    if parameter_id:
        parameter = get_object_or_404(Parameter, pk=parameter_id)

    # --- Parse parameters (same as now) ---
    start_str = request.GET.get('start')
    end_str = request.GET.get('end')
    interval = int(request.GET.get('interval', 60))  # minutes
    fill_method = request.GET.get('fill', 'ffill')
    all_data = request.GET.get('all_data') == 'true'
    show_params = request.GET.get('show_params')
    context = {}
    
    if not show_params and parameter:
        show_params = ['*']
    elif not show_params:
        show_params = ['pm10', 'pm size']
    else:
        show_params = show_params.split(',')

    # From/To: prefer the request, then the shared session, then last 24h.
    # Persist whatever the chart actually uses so the next room/parameter
    # page opens with the same range.
    if start_str and end_str:
        start = parse_chart_datetime(start_str) or (timezone.now() - timedelta(hours=24))
        end = parse_chart_datetime(end_str) or timezone.now()
        save_chart_range_to_session(request, start, end)
    else:
        saved_start, saved_end = load_chart_range_from_session(request)
        if saved_start and saved_end:
            start, end = saved_start, saved_end
        else:
            end = timezone.now()
            start = end - timedelta(hours=24)

    range_mode = (request.GET.get('range_mode') or '').strip().lower()
    if range_mode in ('live', 'fixed'):
        save_chart_range_mode(request, range_mode)

    # === Save resampling settings, then load cached bins ===
    if request.method == 'GET':
        if 'interval' in request.GET:
            request.session['resample_interval'] = int(request.GET.get('interval'))
        if 'fill_method' in request.GET:
            request.session['resample_fill_method'] = request.GET.get('fill_method')

    interval_minutes = int(request.GET.get('interval', request.session.get('resample_interval', DEFAULT_RESAMPLE_MINUTES)))
    fill_method = (
        request.GET.get('fill_method')
        or request.GET.get('fill')
        or request.session.get('resample_fill_method', 'ffill')
    )
    if 'spike_factor' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('spike_factor'))
    elif 'ignore_spikes' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('ignore_spikes'), default=0.0)
    else:
        spike_factor = parse_spike_factor(request.session.get('spike_factor'), default=0.0)
        if spike_factor == 0.0 and request.session.get('ignore_spikes'):
            spike_factor = 2.5

    request.session['resample_interval'] = interval_minutes
    request.session['resample_fill_method'] = fill_method
    request.session['spike_factor'] = spike_factor
    spike_ceiling = remember_spike_ceiling(request)

    context['interval'] = interval_minutes
    context['fill_method'] = fill_method
    context['spike_factor'] = spike_factor
    context['spike_ceiling'] = format_spike_ceiling(spike_ceiling)
    context['ignore_spikes'] = spike_factor > 0

    from dashboard.bin_cache import ChartSpan

    clock = ChartSpan("chart_data")
    clock.meta["interval"] = interval_minutes
    clock.meta["room"] = room.id if room is not None else "-"
    clock.meta["parameter"] = parameter.id if parameter is not None else "-"
    with clock.time("series"):
        resampled = _chart_resampled(
            room,
            parameter,
            start,
            end,
            all_data,
            interval_minutes,
            fill_method,
            spike_factor,
            spike_ceiling,
        )
    clock.note_pairs(_last_chart_pairs.get())
    empty = resampled is None or getattr(resampled, "empty", True)
    clock.meta["rows"] = 0 if empty else len(resampled)
    clock.meta["cols"] = 0 if empty else int(resampled.shape[1])
    raw = is_raw_interval(interval_minutes)
    with clock.time("figure"):
        fig = build_time_series_figure(
            resampled,
            title="Time trend — all recorded values" if raw else "Time trend",
            height=700,
            raw=raw,
            color_by_name=_column_colors(getattr(resampled, "columns", []), room, parameter),
        )

        for trace in fig.data:
            name = (trace.name or "")
            if name.lower() not in show_params and '*' not in show_params:
                trace.visible = 'legendonly'

        events = chart_event_queryset(request, start, end, room=room, parameter=parameter)
        if events:
            for event in events:
                event_ts = timezone.localtime(event.timestamp).replace(tzinfo=None)
                fig.add_vline(
                    x=event_ts,
                    line_width=2.5,
                    line_dash="dashdot",
                    line_color=event.color,
                )
                fig.add_annotation(
                    x=event_ts,
                    yref="paper",
                    y=1.06,
                    text=event.title,
                    showarrow=False,
                    xanchor="center",
                    yanchor="bottom",
                    font=dict(size=13, color=event.color),
                    bgcolor="rgba(15, 23, 42, 0.92)",
                    bordercolor=event.color,
                    borderwidth=1,
                    borderpad=4,
                )

        fig = apply_dark_theme(fig, animate=False)
    import plotly.io as pio
    with clock.time("json"):
        payload = pio.to_json(fig, validate=False, engine='json')
    clock.meta["bytes"] = len(payload)
    clock.emit()
    return HttpResponse(
            payload,
            content_type='application/json'
        )


def _merge_wide(left, right):
    """Column-union of two wide frames. Empty sides are skipped."""
    if left is None or getattr(left, "empty", True):
        return right if right is not None else pd.DataFrame()
    if right is None or getattr(right, "empty", True):
        return left
    frame = left.reindex(left.index.union(right.index))
    for column in right.columns:
        label = column
        if label in frame.columns:
            label = f"{column} (formula)"
        frame[label] = right[column].reindex(frame.index)
    frame.index.name = "timestamp"
    return frame


def _formula_window(start, end, all_data):
    return (None, None) if all_data else (start, end)


def _bound_room_ids(parameter, start, end, all_data, catalog_rooms, catalog_parameters, formulas, groups=None):
    """Rooms that have the measured series an ``x`` leaf reads in this window."""
    from dashboard.parameter_formula import x_measured_parameter_ids

    catalog_ids = [room_id for room_id, _name in catalog_rooms]
    wanted = x_measured_parameter_ids(
        parameter.id, formulas, catalog_rooms, catalog_parameters, groups=groups
    )
    if not wanted:
        return catalog_ids
    query = Measurement.objects.filter(parameter_id__in=wanted)
    if not all_data:
        if start is not None:
            query = query.filter(timestamp__gte=start)
        if end is not None:
            query = query.filter(timestamp__lte=end)
    found = set(query.order_by().values_list("sensor__room_id", flat=True).distinct())
    return [room_id for room_id in catalog_ids if room_id in found]


def _load_formula_frame(pairs, calculated_ids, start, end, all_data, interval_minutes, fill_method, spike_factor, spike_ceiling):
    from dashboard.parameter_formula import FormulaError, formula_catalog, load_keyed_with_calculations

    rooms = list(Room.objects.all())
    parameters = list(Parameter.objects.all())
    catalog_rooms, catalog_parameters, formulas, groups = formula_catalog(rooms, parameters)
    window_start, window_end = _formula_window(start, end, all_data)
    try:
        keyed, _means, calculated = load_keyed_with_calculations(
            pairs,
            calculated_ids,
            window_start,
            window_end,
            interval_minutes,
            fill_method=fill_method,
            spike_factor=spike_factor,
            spike_ceiling=spike_ceiling,
            rooms=catalog_rooms,
            parameters=catalog_parameters,
            formulas=formulas,
            groups=groups,
            tolerance="2min" if is_raw_interval(interval_minutes) else None,
        )
    except FormulaError:
        return pd.DataFrame(), {}, rooms, parameters, formulas
    return keyed, calculated, rooms, parameters, formulas


def _chart_resampled(room, parameter, start, end, all_data, interval_minutes, fill_method, spike_factor, spike_ceiling):
    """Wide frame for one room (columns are parameters) or one parameter (columns are rooms)."""
    from dashboard.bin_cache import ChartSpan, distinct_measurement_pairs, label_frame, load_resampled_pairs
    from dashboard.parameter_formula import FormulaError, evaluate_saved_formula, formula_catalog

    clock = ChartSpan("series")
    clock.meta["interval"] = interval_minutes
    clock.meta["room"] = getattr(room, "id", "-")
    clock.meta["parameter"] = getattr(parameter, "id", "-")
    frame = pd.DataFrame()
    logged_pairs = []
    try:
        if parameter is not None and parameter.is_room_bound:
            with clock.time("formula"):
                rooms = list(Room.objects.all())
                parameters = list(Parameter.objects.all())
                catalog_rooms, catalog_parameters, formulas, groups = formula_catalog(rooms, parameters)
                try:
                    room_ids = _bound_room_ids(
                        parameter, start, end, all_data, catalog_rooms, catalog_parameters, formulas, groups
                    )
                except FormulaError:
                    return frame
                if not room_ids:
                    return frame
                pairs = [(room_id, parameter.id) for room_id in room_ids]
                logged_pairs = pairs
                keyed, _calculated, _rooms, _parameters, _formulas = _load_formula_frame(
                    pairs, [], start, end, all_data, interval_minutes, fill_method, spike_factor, spike_ceiling
                )
                names = {row_id: name for row_id, name in catalog_rooms}
                frame = label_frame(
                    keyed, pairs, lambda room_id, _parameter_id, names=names: names.get(room_id, str(room_id))
                )
            return frame

        if parameter is not None and parameter.is_calculated:
            logged_pairs = [f"calc:{int(parameter.id)}"]
            with clock.time("formula"):
                try:
                    series = evaluate_saved_formula(
                        parameter,
                        None if all_data else start,
                        None if all_data else end,
                        interval_minutes,
                        fill_method=fill_method,
                        spike_factor=spike_factor,
                        spike_ceiling=spike_ceiling,
                        tolerance="2min" if is_raw_interval(interval_minutes) else None,
                    )
                except FormulaError:
                    series = pd.Series(dtype="float64")
                if series is None or series.dropna().empty:
                    return frame
                frame = pd.DataFrame({parameter.name: series.dropna()})
                frame.index.name = "timestamp"
            return frame

        with clock.time("pairs"):
            pairs = distinct_measurement_pairs(
                start,
                end,
                room_id=room.id if room is not None else None,
                parameter_id=parameter.id if parameter is not None else None,
                all_data=all_data,
            )
        clock.meta["pairs"] = len(pairs)
        logged_pairs = list(pairs)
        if pairs:
            with clock.time("cache"):
                keyed, _means = load_resampled_pairs(
                    pairs,
                    None if all_data else start,
                    None if all_data else end,
                    interval_minutes,
                    fill_method=fill_method,
                    spike_factor=spike_factor,
                    spike_ceiling=spike_ceiling,
                )
            with clock.time("label"):
                if parameter is not None:
                    names = {
                        row_id: name
                        for row_id, name in Room.objects.filter(id__in={room_id for room_id, _pid in pairs}).values_list("id", "name")
                    }
                    frame = label_frame(keyed, pairs, lambda room_id, _parameter_id, names=names: names.get(room_id, str(room_id)))
                else:
                    names = {
                        row_id: name
                        for row_id, name in Parameter.objects.filter(id__in={parameter_id for _room_id, parameter_id in pairs}).values_list("id", "name")
                    }
                    frame = label_frame(keyed, pairs, lambda _room_id, parameter_id, names=names: names.get(parameter_id, str(parameter_id)))

        if parameter is None and room is not None:
            with clock.time("formula"):
                for item in Parameter.objects.all():
                    if not item.is_room_bound:
                        continue
                    logged_pairs.append((room.id, item.id))
                    keyed, _calculated, _rooms, _parameters, _formulas = _load_formula_frame(
                        [(room.id, item.id)],
                        [],
                        start,
                        end,
                        all_data,
                        interval_minutes,
                        fill_method,
                        spike_factor,
                        spike_ceiling,
                    )
                    extra = label_frame(
                        keyed,
                        [(room.id, item.id)],
                        lambda _room_id, parameter_id, name=item.name: name,
                    )
                    frame = _merge_wide(frame, extra)
        return frame
    finally:
        empty = frame is None or getattr(frame, "empty", True)
        clock.note_pairs(logged_pairs)
        clock.meta["rows"] = 0 if empty else len(frame)
        clock.meta["cols"] = 0 if empty else int(frame.shape[1])
        clock.emit()
        _last_chart_pairs.set(clock.pair_list)


def _pattern_source(room, parameter, rooms, parameters, start, end, all_data, interval_minutes, spike_factor, spike_ceiling):
    """One timestamp/value frame for the patterns page, from cached bins or a formula."""
    from dashboard.bin_cache import label_frame, load_resampled_pairs
    from dashboard.parameter_formula import FormulaError, formula_catalog, load_keyed_with_calculations
    from dashboard.series_selection import pair_key

    window_start = None if all_data else start
    window_end = None if all_data else end
    if parameter.is_room_bound:
        try:
            catalog_rooms, catalog_parameters, formulas, groups = formula_catalog(rooms, parameters)
            keyed, _means, _calculated = load_keyed_with_calculations(
                [(room.id, parameter.id)],
                [],
                window_start,
                window_end,
                interval_minutes,
                fill_method="ffill",
                spike_factor=spike_factor,
                spike_ceiling=spike_ceiling,
                rooms=catalog_rooms,
                parameters=catalog_parameters,
                formulas=formulas,
                groups=groups,
                tolerance="2min" if is_raw_interval(interval_minutes) else None,
            )
        except FormulaError:
            return pd.DataFrame()
        key = pair_key(room.id, parameter.id)
        series = keyed[key] if keyed is not None and key in getattr(keyed, "columns", []) else None
    elif parameter.is_calculated:
        try:
            catalog_rooms, catalog_parameters, formulas, groups = formula_catalog(rooms, parameters)
            _keyed, _means, calculated = load_keyed_with_calculations(
                [],
                [parameter.id],
                window_start,
                window_end,
                interval_minutes,
                fill_method="ffill",
                spike_factor=spike_factor,
                spike_ceiling=spike_ceiling,
                rooms=catalog_rooms,
                parameters=catalog_parameters,
                formulas=formulas,
                groups=groups,
                tolerance="2min" if is_raw_interval(interval_minutes) else None,
            )
        except FormulaError:
            return pd.DataFrame()
        series = calculated.get(parameter.id)
    else:
        pairs = [(room.id, parameter.id)]
        keyed, _means = load_resampled_pairs(
            pairs,
            window_start,
            window_end,
            interval_minutes,
            fill_method="ffill",
            spike_factor=spike_factor,
            spike_ceiling=spike_ceiling,
        )
        labeled = label_frame(keyed, pairs, lambda _room_id, _parameter_id: parameter.name)
        if labeled.empty:
            return pd.DataFrame()
        series = labeled.iloc[:, 0]
    if series is None or series.dropna().empty:
        return pd.DataFrame()
    values = series.dropna()
    return pd.DataFrame({"timestamp": values.index, "value": values.to_numpy()})


def room_graph_fragment(request, room_id):
    """Returns ONLY the graph for HTMX (fragment)"""
    room = get_object_or_404(Room, id=room_id)
    view_type = request.GET.get('view', 'trend')
    all_data = request.GET.get('all') == 'true'

    # Date filter
    if all_data:
        start_date = None
        end_date = timezone.now()
    else:
        start_date_str = request.GET.get('start_date')
        end_date_str = request.GET.get('end_date')
        days = request.GET.get('days')

        if days:
            try:
                days_int = int(days)
                start_date = timezone.now() - timedelta(days=days_int)
                end_date = timezone.now()
            except:
                start_date = timezone.now() - timedelta(days=14)
                end_date = timezone.now()
        elif start_date_str and end_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d')
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').replace(hour=23, minute=59, second=59)
            except ValueError:
                start_date = timezone.now() - timedelta(days=14)
                end_date = timezone.now()
        else:
            start_date = timezone.now() - timedelta(days=14)
            end_date = timezone.now()

    # Get measurements
    qs = Measurement.objects.filter(sensor__room=room)
    if not all_data:
        qs = qs.filter(timestamp__gte=start_date, timestamp__lte=end_date)

    measurements = qs.select_related('parameter').order_by('timestamp')

    if not measurements.exists():
        return HttpResponse('<div class="text-center py-20 text-slate-400">No data for the selected period.</div>')

    df = pd.DataFrame(list(measurements.values('timestamp', 'value', 'parameter__name')))
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df = df.rename(columns={'parameter__name': 'parameter'})

    fig = None

    if view_type == 'trend':
        fig = px.line(df, x='timestamp', y='value', color='parameter',
                     title=f'Time trend - {room.name}', height=700)

    elif view_type == 'correlation':
        pivot = df.pivot_table(index='timestamp', columns='parameter', values='value')
        corr_matrix = pivot.corr().round(2)

        # Option 1: Improved Heatmap
        fig = px.imshow(corr_matrix, 
                       text_auto=True, 
                       aspect="auto", 
                       color_continuous_scale='RdBu_r',
                       title='Correlation between parameters')
        fig.update_traces(hovertemplate='%{y} and %{x}<br>Correlation: %{z:.2f}<extra></extra>')

    elif view_type == 'correlation_network':
        # Network Graph alternative
        corr_matrix = df.pivot_table(index='timestamp', columns='parameter', values='value').corr()
        
        import networkx as nx
        G = nx.Graph()
        
        params = corr_matrix.columns
        for i in range(len(params)):
            for j in range(i+1, len(params)):
                corr = abs(corr_matrix.iloc[i,j])
                if corr > 0.3:  # show only significant correlations
                    G.add_edge(params[i], params[j], weight=corr)

        pos = nx.spring_layout(G, seed=42)
        
        edge_x = []
        edge_y = []
        for edge in G.edges():
            x0, y0 = pos[edge[0]]
            x1, y1 = pos[edge[1]]
            edge_x.extend([x0, x1, None])
            edge_y.extend([y0, y1, None])

        edge_trace = go.Scatter(
            x=edge_x, y=edge_y,
            line=dict(width=2, color='#60a5fa'),
            hoverinfo='none',
            mode='lines')

        node_x = []
        node_y = []
        node_text = []
        for node in G.nodes():
            x, y = pos[node]
            node_x.append(x)
            node_y.append(y)
            node_text.append(node)

        node_trace = go.Scatter(
            x=node_x, y=node_y,
            mode='markers+text',
            text=node_text,
            textposition="top center",
            marker=dict(
                size=25,
                color='#3b82f6',
                line=dict(width=2, color='#1e40af')
            ),
            hoverinfo='text'
        )

        fig = go.Figure(data=[edge_trace, node_trace])
        fig.update_layout(
            title='Correlation network between parameters',
            height=700,
            showlegend=False,
            plot_bgcolor='rgba(15,23,42,0.7)'
        )

    elif view_type == 'hourly':
        df['hour'] = df['timestamp'].dt.hour
        hourly = df.groupby(['hour', 'parameter'])['value'].mean().reset_index()
        fig = px.line(hourly, x='hour', y='value', color='parameter',
                     title='Daily pattern (average by hour)', markers=True)
        fig.update_layout(xaxis=dict(tickmode='linear', dtick=1))

    elif view_type == 'weekly':
        df['dayofweek'] = df['timestamp'].dt.day_name()
        weekly = df.groupby(['dayofweek', 'parameter'])['value'].mean().reset_index()
        fig = px.line(weekly, x='dayofweek', y='value', color='parameter',
                     title='Weekly pattern',
                     category_orders={"dayofweek": ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"]})

    if fig:
        fig = apply_dark_theme(fig)
        return HttpResponse(fig.to_html(full_html=False, include_plotlyjs='cdn'))

    return HttpResponse('<div class="text-center py-20 text-slate-400">No graphical data.</div>')

def create_aqi_gauge(aqi_value):
    """Smaller AQI Gauge with color coding"""
    if not aqi_value:
        aqi_value = 0
    
    # Color coding
    if aqi_value <= 50:
        color = "#10b981"      # Green
        status = "Good"
    elif aqi_value <= 100:
        color = "#eab308"      # Yellow
        status = "Moderate"
    elif aqi_value <= 150:
        color = "#f97316"      # Orange
        status = "Unhealthy"
    elif aqi_value <= 200:
        color = "#ef4444"      # Red
        status = "Very unhealthy"
    else:
        color = "#7c3aed"      # Purple
        status = "Hazardous"

    fig = go.Figure(go.Indicator(
        mode="gauge+number",
        value=aqi_value,
        domain={'x': [0, 1], 'y': [0, 1]},
        #title={'text': "AQI", 'font': {'size': 16}},
        gauge={
            'axis': {'range': [0, 500], 'tickwidth': 1, 'tickcolor': "#64748b"},
            'bar': {'color': color},
            'bgcolor': "rgba(15,23,42,0.6)",
            'borderwidth': 1,
            'bordercolor': "#475569",
            'steps': [
                {'range': [0, 50], 'color': 'rgba(16,185,129,0.25)'},
                {'range': [50, 100], 'color': 'rgba(234,179,8,0.25)'},
                {'range': [100, 150], 'color': 'rgba(249,115,22,0.25)'},
                {'range': [150, 200], 'color': 'rgba(239,68,68,0.25)'},
                {'range': [200, 300], 'color': 'rgba(124,58,237,0.25)'},
            ],
            'threshold': {
                'line': {'color': "white", 'width': 3},
                'thickness': 0.8,
                'value': aqi_value
            }
        }
    ))

    fig.update_layout(
        height=80,                    # smaller height
        margin=dict(l=10, r=10, t=10, b=10),
        paper_bgcolor='rgba(0,0,0,0)',
        font=dict(color='#e2e8f0', size=10)
    )

    return fig.to_html(full_html=False, include_plotlyjs='cdn')
    
def dashboard_overview(request):
    with tick('load_rooms'):
        rooms = Room.objects.all().order_by('order')
    
    with tick('room_data'):
        room_data = cache.get('dashboard_room_data', [])
        if not room_data:
            for room in rooms:
                # Latest measurements (we still show all parameters in the table)
                #latest = Measurement.objects.filter(sensor__room=room)\
                #    .select_related('parameter', 'sensor')\
                #    .order_by('parameter__order', '-timestamp')\
                #    .distinct('parameter__order')[:8]
                
                tparams = Parameter.objects.all().order_by('order')
                params = [{'name':x.name, 'id':x.id, 'unit':x.unit} for x in tparams if cache.get("last_value" + str(room.id) + "_" + str(x.id), 0)]
                
                """
                # Mini graph - only AQI for the last 24 hours
                mini_fig = None
                aqi_measurements = Measurement.objects.filter(
                    sensor__room=room,
                    parameter__name__iexact="AQI",   # look for parameter named AQI (case-insensitive)
                    timestamp__gte=timezone.now() - timedelta(hours=24)
                ).order_by('timestamp')
                
                if aqi_measurements.exists() and 1 == 2:
                    df = pd.DataFrame(list(aqi_measurements.values('timestamp', 'value')))
                    df['timestamp'] = pd.to_datetime(df['timestamp'])
                    
                    fig = px.line(df, x='timestamp', y='value', 
                                 title='', 
                                 height=140,
                                 line_shape='linear')
                    
                    fig.update_layout(
                        margin=dict(l=0, r=0, t=10, b=0),
                        showlegend=False,
                        xaxis=dict(showgrid=False, showticklabels=False, zeroline=False),
                        yaxis=dict(showgrid=True, gridcolor='rgba(148,163,184,0.2)', title=None),
                        plot_bgcolor='rgba(0,0,0,0)',
                        paper_bgcolor='rgba(0,0,0,0)',
                        font=dict(size=10, color='#94a3b8')
                    )
                    
                    # Add slight green/color coding for AQI
                    fig.update_traces(line=dict(color='#10b981', width=2.5))
                    
                    mini_fig = fig.to_html(full_html=False, include_plotlyjs='cdn')

                # AQI Gauge for the card
                aqi_gauge = None
                latest_aqi = Measurement.objects.filter(
                    sensor__room=room,
                    parameter__name__iexact="AQI"
                ).order_by('-timestamp').first()
                
                if latest_aqi:
                    aqi_gauge = create_aqi_gauge(latest_aqi.value)
                """
                    
                room_data.append({
                    'room': room,
                    'latest': params,
                    #'mini_fig': mini_fig,
                    #'aqi_gauge': aqi_gauge,
                    #'has_aqi': aqi_measurements.exists()
                })
            cache.set('dashboard_room_data', room_data, 600)

    context = {'room_data': room_data}
    return render(request, 'dashboard/overview.html', context)

def dashboard(request):
    # Get last 7 days of data (you can change this)
    measurements = Measurement.objects.select_related('sensor', 'sensor__room', 'parameter')\
        .order_by('timestamp')\
        .filter(timestamp__gte=pd.Timestamp.now() - pd.Timedelta(days=7))

    if not measurements.exists():
        return render(request, 'dashboard/dashboard.html', {'no_data': True})

    df = pd.DataFrame(list(measurements.values(
        'timestamp', 
        'value', 
        'parameter__name', 
        'sensor__room__name',
        'sensor__name'
    )))

    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df = df.rename(columns={
        'parameter__name': 'parameter',
        'sensor__room__name': 'room'
    })

    from dashboard.chart_colors import normalize_color

    color_map = {
        name: normalize_color(color)
        for name, color in Parameter.objects.values_list("name", "color")
        if normalize_color(color)
    }
    fig_main = px.line(
        df, 
        x='timestamp', 
        y='value', 
        color='parameter',
        facet_col='room',
        title='Measurements by rooms and parameters (last 7 days)',
        labels={'value': 'Value', 'timestamp': 'Time'},
        color_discrete_map=color_map or None,
    )
    fig_main.update_layout(height=700)

    # Latest values (table)
    latest = df.groupby(['room', 'parameter']).last().reset_index()

    context = {
        'fig_main': fig_main.to_html(full_html=False, include_plotlyjs='cdn'),
        'latest_data': latest.to_dict('records'),
        'rooms': Sensor.objects.values_list('room__name', flat=True).distinct()
    }

    return render(request, 'dashboard/dashboard.html', context)


def parameter_detail(request, parameter_id):
    from django.utils.dateparse import parse_datetime
    parameter = get_object_or_404(Parameter, id=parameter_id)
    if request.method == "GET":
        from django.core.cache import cache
        from django.db.models import F

        Parameter.objects.filter(pk=parameter.pk).update(view_count=F("view_count") + 1)
        cache.delete("all_parameters")
        cache.delete("all_parameters_v2")
    
    view_type = request.GET.get('view', 'trend')
    start_date, end_date, all_data = resolve_chart_range(request)
    context_start = start_date.strftime('%Y-%m-%d') if start_date else ''
    context_end = end_date.strftime('%Y-%m-%d') if end_date else ''

    # Latest measurements for this parameter (by rooms)
        

    context = {
        'parameter': parameter,
        'start_date': context_start,
        'end_date': context_end,
        'view_type': view_type,
        'all_data': all_data,
        'chart_range_mode': load_chart_range_mode(request),
        'start': start_date,
        'end': end_date,
        'rooms':Room.objects.all(),
        'active_quick': active_quick_key(
            start_date, end_date, all_data, live=load_chart_range_mode(request) == 'live'
        ),
        'show_events': want_chart_events(request),
        'show_all_events': want_all_chart_events(request),
    }

    # === Save / read resampling settings from session ===
    if request.method == 'GET':
        # If user sends new values → save to session
        if 'interval' in request.GET:
            request.session['resample_interval'] = int(request.GET.get('interval'))
        if 'fill_method' in request.GET:
            request.session['resample_fill_method'] = request.GET.get('fill_method')

    # Resampling parameters
    interval_minutes = int(request.GET.get('interval', request.session.get('resample_interval', DEFAULT_RESAMPLE_MINUTES)))
    fill_method = request.GET.get('fill_method', request.session.get('resample_fill_method', 'ffill'))
    if 'spike_factor' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('spike_factor'))
    elif 'ignore_spikes' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('ignore_spikes'), default=0.0)
    else:
        spike_factor = parse_spike_factor(request.session.get('spike_factor'), default=0.0)
        if spike_factor == 0.0 and request.session.get('ignore_spikes'):
            spike_factor = 2.5

    # Persist in session
    request.session['resample_interval'] = interval_minutes
    request.session['resample_fill_method'] = fill_method
    request.session['spike_factor'] = spike_factor
    spike_ceiling = remember_spike_ceiling(request)

    context['interval'] = interval_minutes
    context['fill_method'] = fill_method
    context['spike_factor'] = spike_factor
    context['spike_ceiling'] = format_spike_ceiling(spike_ceiling)
    context['ignore_spikes'] = spike_factor > 0  # backward compat

    formula_error = None
    if request.method == "POST":
        from django.shortcuts import redirect
        from dashboard.parameter_formula import FormulaError, save_parameter_formula

        try:
            save_parameter_formula(parameter, request.POST.get("formula", ""))
        except FormulaError as exc:
            formula_error = str(exc)
        else:
            return redirect(request.path)

    if parameter.is_calculated and formula_error is None:
        from dashboard.parameter_formula import FormulaError, validate_parameter_formula, _django_catalog

        try:
            rooms, parameters, formulas, groups = _django_catalog()
            validate_parameter_formula(parameter.formula, rooms, parameters, formulas, parameter.id, groups)
        except FormulaError as exc:
            formula_error = str(exc)

    context["formula_error"] = formula_error
    context["formula_value"] = request.POST.get("formula", parameter.formula) if formula_error else parameter.formula
    context["formula_rooms"] = Room.objects.all().order_by("order", "name")
    context["formula_groups"] = RoomGroup.objects.prefetch_related("rooms").order_by("name")
    context["formula_parameters"] = Parameter.objects.all()

    if parameter.is_calculated:
        context["show_chart"] = True
    else:
        exists_qs = Measurement.objects.filter(parameter=parameter)
        if not all_data and start_date and end_date:
            exists_qs = exists_qs.filter(timestamp__gte=start_date, timestamp__lte=end_date)
        context["show_chart"] = exists_qs.exists()
        if not context["show_chart"]:
            context["no_data"] = True

    return render(request, 'dashboard/parameter_detail.html', context)


def export_parameter_csv(request, parameter_id):
    from django.utils.dateparse import parse_datetime

    parameter = get_object_or_404(Parameter, id=parameter_id)

    # Date filter
    # Form from parameter_detail sends start/end (datetime-local);
    # older clients may still send start_date/end_date (date-only).
    all_data = request.GET.get('all') == 'true'
    if all_data:
        start_date = None
        end_date = timezone.now()
    else:
        start_date_str = request.GET.get('start') or request.GET.get('start_date')
        end_date_str = request.GET.get('end') or request.GET.get('end_date')
        if start_date_str and end_date_str:
            try:
                start_date = parse_datetime(start_date_str)
                if start_date is None:
                    start_date = datetime.strptime(start_date_str[:10], '%Y-%m-%d')
                end_date = parse_datetime(end_date_str)
                if end_date is None:
                    end_date = datetime.strptime(end_date_str[:10], '%Y-%m-%d').replace(
                        hour=23, minute=59, second=59
                    )
                if timezone.is_naive(start_date):
                    start_date = timezone.make_aware(start_date)
                if timezone.is_naive(end_date):
                    end_date = timezone.make_aware(end_date)
            except (ValueError, TypeError):
                start_date = timezone.now() - timedelta(days=30)
                end_date = timezone.now()
        else:
            start_date = timezone.now() - timedelta(days=30)
            end_date = timezone.now()

    # Resampling parameters
    interval_minutes = int(request.GET.get('interval', DEFAULT_RESAMPLE_MINUTES))
    fill_method = request.GET.get('fill_method') or request.GET.get('fill', 'ffill')
    if 'spike_factor' in request.GET:
        spike_factor = parse_spike_factor(request.GET.get('spike_factor'))
    else:
        spike_factor = parse_spike_factor(request.GET.get('ignore_spikes'), default=0.0)
    spike_ceiling = remember_spike_ceiling(request)

    resampled = _chart_resampled(
        None,
        parameter,
        start_date,
        end_date,
        all_data,
        interval_minutes,
        fill_method,
        spike_factor,
        spike_ceiling,
    )
    if resampled is None or resampled.empty:
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{parameter.name}_no_data.csv"'
        return response

    # Prepare for CSV
    resampled = resampled.reset_index()
    if 'timestamp' in resampled.columns:
        resampled['timestamp'] = pd.to_datetime(resampled['timestamp']).dt.strftime('%Y-%m-%d %H:%M:%S')

    # Filename
    filename = f"{parameter.name.replace(' ', '_')}_{interval_file_label(interval_minutes)}.csv"

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    resampled.to_csv(response, index=False, encoding='utf-8')

    return response

from django.db.models import Avg
import numpy as np
from scipy.stats import linregress

def trends_view(request):
    parameters = Parameter.objects.all()
    trends_data = []
    
    for param in parameters:
        measurements = Measurement.objects.filter(
            parameter=param,
            timestamp__gte=timezone.now() - timedelta(days=30)
        ).select_related('sensor__room')
        
        if not measurements.exists():
            continue
            
        rooms_data = []
        
        for room in Room.objects.all():
            room_measurements = measurements.filter(sensor__room=room)
            if room_measurements.count() < 5:
                continue
                
            df = pd.DataFrame(list(room_measurements.values('timestamp', 'value')))
            df['timestamp'] = pd.to_datetime(df['timestamp'])
            df = df.sort_values('timestamp')
            
            x = np.arange(len(df))
            y = df['value'].values
            slope, _, r_value, _, _ = linregress(x, y)
            
            current_avg = room_measurements.filter(
                timestamp__gte=timezone.now() - timedelta(days=7)
            ).aggregate(Avg('value'))['value__avg'] or 0
            
            prev_avg = room_measurements.filter(
                timestamp__gte=timezone.now() - timedelta(days=14),
                timestamp__lt=timezone.now() - timedelta(days=7)
            ).aggregate(Avg('value'))['value__avg'] or current_avg
            
            change_7d = ((current_avg - prev_avg) / prev_avg * 100) if prev_avg != 0 else 0

            # === SMART COLORING based on higher_is_worse ===
            if param.higher_is_worse:
                # Higher = worse → negative slope is good
                trend_color = 'text-emerald-400' if slope <= 0 else 'text-red-400'
            else:
                # Higher = better (e.g. temperature) → positive slope can be good
                trend_color = 'text-emerald-400' if slope >= 0 else 'text-amber-400'

            rooms_data.append({
                'room': room,
                'current_value': round(current_avg, 2),
                'slope': round(slope, 4),
                'change_7d': round(change_7d, 1),
                'r_squared': round(r_value**2, 3),
                'trend_color': trend_color,
            })
        
        # Sorting: for "bad" parameters we want the smallest slope on top
        if param.higher_is_worse:
            rooms_data.sort(key=lambda x: x['slope'])           # smaller (more negative) = better
        else:
            rooms_data.sort(key=lambda x: x['slope'], reverse=True)

        trends_data.append({
            'parameter': param,
            'rooms': rooms_data[:12]
        })
    
    context = {'trends_data': trends_data}
    return render(request, 'dashboard/trends.html', context)


def correlations_view(request):
    """Cross-room / cross-parameter correlation page.

    The user picks any number of rooms and parameters plus a time window.
    Each (room, parameter) pair becomes a resampled series; Pearson or
    Spearman r is then computed between every pair of series.
    """
    from rooms.models import RoomGroup
    import json
    from dashboard.correlations import (
        MAX_SERIES,
        MIN_OVERLAP,
        downsample_series,
        make_series_label,
        pairwise_correlations,
    )
    from dashboard.series_selection import (
        encode_series_entry,
        expand_series_pairs,
        pairs_filter,
        parse_id_list,
        parse_series_entries,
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
    from django.shortcuts import redirect

    rooms = list(Room.objects.all().order_by("order", "name"))
    parameters = list(Parameter.objects.all())
    groups = list(RoomGroup.objects.prefetch_related("rooms").order_by("name"))
    valid_room_ids = {room.id for room in rooms}
    valid_parameter_ids = {param.id for param in parameters}

    selected_room_ids = parse_id_list(request.GET.getlist("room"))
    selected_parameter_ids = parse_id_list(request.GET.getlist("parameter"))
    series_entries = parse_series_entries(
        request.GET.getlist("series"), valid_room_ids, valid_parameter_ids
    )

    TEMPLATE_KEY = "corr_templates"
    ACTIVE_TEMPLATE_KEY = "corr_active_template"
    PERIOD_KEYS = ("start", "end", "all", "range_mode", "quick", "quickh")
    SETTING_KEYS = (
        "interval",
        "fill_method",
        "spike_factor",
        "spike_ceiling",
        "method",
        "min_overlap",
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
                    "series": [
                        encode_series_entry(pair, enabled) for pair, enabled in series_entries
                    ],
                    "diffs": [],
                    "settings": {key: request.GET.get(key, "") for key in SETTING_KEYS},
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
        stored_settings = stored.get("settings") if isinstance(stored.get("settings"), dict) else None
        return redirect(
            url_for_selection(
                request,
                selected_room_ids,
                selected_parameter_ids,
                [encode_series_entry(pair, enabled) for pair, enabled in series_entries],
                [],
                PERIOD_KEYS if stored_settings is not None else PERIOD_KEYS + SETTING_KEYS,
                overrides=stored_settings,
            )
        )

    enabled_explicit = [pair for pair, enabled in series_entries if enabled]
    # Remember last checkbox set, but only auto-compute when the query
    # string actually carries a selection (shareable URLs still work).
    # selection=1 is the form itself, so Clear all can store an empty set.
    has_query_selection = bool(
        selected_room_ids or selected_parameter_ids or series_entries
    )
    explicit_form = has_query_selection or request.GET.get("selection") == "1"
    if explicit_form:
        request.session["corr_rooms"] = selected_room_ids
        request.session["corr_parameters"] = selected_parameter_ids
        request.session["corr_series"] = [
            encode_series_entry(pair, enabled) for pair, enabled in series_entries
        ]
    elif not request.GET:
        selected_room_ids = parse_id_list(request.session.get("corr_rooms") or [])
        selected_parameter_ids = parse_id_list(request.session.get("corr_parameters") or [])
        series_entries = parse_series_entries(
            request.session.get("corr_series") or [],
            valid_room_ids,
            valid_parameter_ids,
        )
        enabled_explicit = [pair for pair, enabled in series_entries if enabled]

    method = (request.GET.get("method") or "pearson").strip().lower()
    if method not in ("pearson", "spearman"):
        method = "pearson"

    try:
        min_overlap = int(request.GET.get("min_overlap", MIN_OVERLAP) or MIN_OVERLAP)
    except (TypeError, ValueError):
        min_overlap = MIN_OVERLAP
    min_overlap = max(5, min(min_overlap, 500))

    start_date, end_date, all_data = resolve_chart_range(request, default_hours=168)
    if start_date and end_date:
        save_chart_range_to_session(request, start_date, end_date)
    context_start = start_date.strftime("%Y-%m-%d") if start_date and not all_data else ""
    context_end = end_date.strftime("%Y-%m-%d") if end_date and not all_data else ""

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
    measured_ids, measured_explicit, calculated_series_ids = partition_parameters(
        selected_parameter_ids, enabled_explicit, calculated_ids
    )
    series_pairs = expand_series_pairs(
        selected_room_ids, measured_ids, measured_explicit
    )
    pair_room_ids = {room_id for room_id, _param_id in series_pairs}
    pair_parameter_ids = {param_id for _room_id, param_id in series_pairs}
    pair_rooms = [room for room in rooms if room.id in pair_room_ids]
    pair_parameters = [param for param in parameters if param.id in pair_parameter_ids]
    include_room = len(pair_rooms) != 1
    include_parameter = len(pair_parameters) != 1
    n_series_selected = len(series_pairs) + len(calculated_series_ids)
    selected_series = [
        {
            "room_id": room_id,
            "parameter_id": param_id,
            "room_name": room_by_id[room_id].name,
            "parameter_name": parameter_by_id[param_id].name,
            "unit": parameter_by_id[param_id].unit or "",
            "key": f"{room_id}:{param_id}",
            "enabled": enabled,
        }
        for (room_id, param_id), enabled in series_entries
    ]
    truncated = False
    compute_error = None
    should_compute = has_query_selection and n_series_selected >= 2

    corr_matrix = None
    pairs = []
    fig_html = None
    scatter_json = "{}"
    series_count = 0
    sample_count = 0
    skipped_constant = 0
    title = "Correlations"

    if should_compute and n_series_selected > MAX_SERIES:
        truncated = True
        compute_error = (
            f"That selection would build {n_series_selected} series "
            f"(limit is {MAX_SERIES}). Uncheck some rooms or parameters, "
            "or add only the individual series you need."
        )
        should_compute = False
    elif has_query_selection and n_series_selected == 0 and series_entries:
        compute_error = "Every individual series is disabled."
    elif has_query_selection and n_series_selected == 1:
        compute_error = "Need at least two series — add another room, parameter, or combination."
    elif has_query_selection and n_series_selected == 0:
        compute_error = "Select at least one room and one parameter, or add individual series."

    if should_compute:
        from dashboard.bin_cache import label_frame
        from dashboard.parameter_formula import (
            FormulaError,
            add_calculated_columns,
            formula_catalog,
            load_keyed_with_calculations,
        )

        catalog_rooms, catalog_parameters, formulas, formula_groups = formula_catalog(rooms, parameters)
        try:
            keyed, _raw_means, calculated = load_keyed_with_calculations(
                series_pairs,
                calculated_series_ids,
                None if all_data else start_date,
                None if all_data else end_date,
                interval_minutes,
                fill_method=fill_method,
                spike_factor=spike_factor,
                spike_ceiling=spike_ceiling,
                rooms=catalog_rooms,
                parameters=catalog_parameters,
                formulas=formulas,
                groups=formula_groups,
                tolerance="2min" if is_raw_interval(interval_minutes) else None,
            )
        except FormulaError as exc:
            compute_error = str(exc)
            keyed, calculated = None, {}
        if compute_error is None:
            resampled = label_frame(
                keyed,
                series_pairs,
                lambda room_id, parameter_id: make_series_label(
                    room_by_id[room_id].name,
                    parameter_by_id[parameter_id].name,
                    include_room=include_room,
                    include_parameter=include_parameter,
                ),
            )
            resampled = add_calculated_columns(
                resampled,
                {parameter_id: calculated.get(parameter_id) for parameter_id in calculated_series_ids},
                parameter_by_id,
            )
        else:
            resampled = pd.DataFrame()
        if resampled is None or resampled.empty:
            if compute_error is None:
                compute_error = (
                    "No recorded samples in this period."
                    if is_raw_interval(interval_minutes)
                    else "No overlapping samples after resampling."
                )
        else:
                resampled = resampled.dropna(axis=1, how="all")
                series_count = len(resampled.columns)
                sample_count = int(len(resampled))
                if series_count < 2:
                    compute_error = (
                        "Fewer than two series have data in this period."
                    )
                else:
                    corr_matrix, pairs, _counts = pairwise_correlations(
                        resampled, method=method, min_overlap=min_overlap
                    )
                    skipped_constant = series_count * (series_count - 1) // 2 - len(pairs)

                    if include_room and include_parameter:
                        title = "Cross-series correlation"
                    elif include_room:
                        title = f"Room correlation — {pair_parameters[0].name}"
                    else:
                        title = f"Parameter correlation — {pair_rooms[0].name}"

                    method_label = "Pearson" if method == "pearson" else "Spearman"
                    if corr_matrix.empty or corr_matrix.shape[0] < 2:
                        compute_error = (
                            "Not enough overlapping samples to compute correlations."
                        )
                    else:
                        bin_label = (
                            "all recorded points"
                            if is_raw_interval(interval_minutes)
                            else f"{interval_minutes} min bins"
                        )
                        fig = px.imshow(
                            corr_matrix,
                            text_auto=".2f",
                            aspect="auto",
                            color_continuous_scale="RdBu_r",
                            zmin=-1,
                            zmax=1,
                            title=f"{title} ({method_label}, {bin_label})",
                        )
                        height = min(1100, max(420, 90 + 34 * series_count))
                        fig.update_layout(
                            height=height,
                            xaxis=dict(tickangle=45, side="bottom"),
                            yaxis=dict(autorange="reversed"),
                            coloraxis_colorbar=dict(title="r"),
                        )
                        fig = apply_dark_theme(fig, animate=False)
                        fig_html = fig.to_html(
                            full_html=False, include_plotlyjs="cdn"
                        )
                        try:
                            scatter_json = json.dumps(
                                downsample_series(resampled),
                                ensure_ascii=False,
                                allow_nan=False,
                            )
                        except (TypeError, ValueError):
                            scatter_json = "{}"

                        if request.GET.get("format") == "csv":
                            response = HttpResponse(content_type="text/csv")
                            filename = f"correlations_{method}_{interval_file_label(interval_minutes)}.csv"
                            response["Content-Disposition"] = (
                                f'attachment; filename="{filename}"'
                            )
                            corr_matrix.to_csv(response, float_format="%.4f")
                            return response

    period_label = "all data" if all_data else None
    if not period_label and start_date and end_date:
        period_label = (
            f"{timezone.localtime(start_date).strftime('%d %b %Y %H:%M')} – "
            f"{timezone.localtime(end_date).strftime('%d %b %Y %H:%M')}"
        )

    groups_payload = [
        {"id": g.id, "name": g.name, "room_ids": [r.id for r in g.rooms.all()]}
        for g in groups
    ]

    context = {
        "rooms": rooms,
        "parameters": parameters,
        "groups": groups,
        "groups_json": json.dumps(groups_payload),
        "selected_room_ids": set(selected_room_ids),
        "selected_parameter_ids": set(selected_parameter_ids),
        "selected_series": selected_series,
        "method": method,
        "min_overlap": min_overlap,
        "start_date": context_start,
        "end_date": context_end,
        "start": start_date,
        "end": end_date,
        "all_data": all_data,
        "interval": interval_minutes,
        "fill_method": fill_method,
        "spike_factor": spike_factor,
        "spike_ceiling": format_spike_ceiling(spike_ceiling),
        "fig": fig_html,
        "pairs": pairs,
        "scatter_json": scatter_json,
        "compute_error": compute_error,
        "truncated": truncated,
        "has_query_selection": has_query_selection,
        "series_count": series_count,
        "sample_count": sample_count,
        "sample_label": "timestamps" if is_raw_interval(interval_minutes) else "bins",
        "pair_count": len(pairs),
        "skipped_constant": skipped_constant,
        "period_label": period_label,
        "title": title,
        "n_series_selected": n_series_selected,
        "max_series": MAX_SERIES,
        "templates": list_templates(request.session, TEMPLATE_KEY),
        "active_template": active_template_name(request, ACTIVE_TEMPLATE_KEY),
        "active_quick": active_quick_key(
            start_date, end_date, all_data, live=load_chart_range_mode(request) == "live"
        ),
    }
    return render(request, "dashboard/correlations.html", context)


def patterns_view(request):
    """Average values by hour of day and weekday for one room × parameter."""
    from django.utils.dateparse import parse_datetime
    from dashboard.patterns import (
        calendar_hour_means,
        hourly_profile,
        prepare_frame,
        summarize_patterns,
        weekday_hour_matrices,
        weekday_profile,
    )

    rooms = list(Room.objects.all().order_by("order", "name"))
    parameters = list(Parameter.objects.all())

    selected_room_id = None
    selected_parameter_id = None
    raw_room = request.GET.get("room")
    raw_param = request.GET.get("parameter")
    try:
        if raw_room:
            selected_room_id = int(raw_room)
    except (TypeError, ValueError):
        selected_room_id = None
    try:
        if raw_param:
            selected_parameter_id = int(raw_param)
    except (TypeError, ValueError):
        selected_parameter_id = None

    has_query_selection = bool(raw_room or raw_param)
    if has_query_selection:
        request.session["pattern_room"] = selected_room_id
        request.session["pattern_parameter"] = selected_parameter_id
    elif not request.GET:
        selected_room_id = request.session.get("pattern_room")
        selected_parameter_id = request.session.get("pattern_parameter")

    selected_room = next((r for r in rooms if r.id == selected_room_id), None)
    selected_parameter = next((p for p in parameters if p.id == selected_parameter_id), None)

    all_data = request.GET.get("all") == "true"
    start_date_str = request.GET.get("start")
    end_date_str = request.GET.get("end")
    quick_days = request.GET.get("quick")
    quick_hours = request.GET.get("quickh")

    if all_data:
        start_date = None
        end_date = timezone.now()
        context_start = ""
        context_end = ""
    else:
        if quick_days:
            try:
                days = int(quick_days)
                start_date = timezone.now() - timedelta(days=days)
                end_date = timezone.now()
            except (TypeError, ValueError):
                start_date = timezone.now() - timedelta(days=30)
                end_date = timezone.now()
        elif quick_hours:
            try:
                hours = int(quick_hours)
                start_date = timezone.now() - timedelta(hours=hours)
                end_date = timezone.now()
            except (TypeError, ValueError):
                start_date = timezone.now() - timedelta(days=30)
                end_date = timezone.now()
        elif start_date_str and end_date_str:
            try:
                start_date = parse_datetime(start_date_str)
                end_date = parse_datetime(end_date_str)
                if start_date is None:
                    start_date = datetime.strptime(start_date_str[:10], "%Y-%m-%d")
                if end_date is None:
                    end_date = datetime.strptime(end_date_str[:10], "%Y-%m-%d").replace(
                        hour=23, minute=59, second=59
                    )
                if timezone.is_naive(start_date):
                    start_date = timezone.make_aware(start_date)
                if timezone.is_naive(end_date):
                    end_date = timezone.make_aware(end_date)
            except (ValueError, TypeError):
                start_date = timezone.now() - timedelta(days=30)
                end_date = timezone.now()
        else:
            start_date = timezone.now() - timedelta(days=30)
            end_date = timezone.now()

        context_start = start_date.strftime("%Y-%m-%d") if start_date else ""
        context_end = end_date.strftime("%Y-%m-%d") if end_date else ""

    if "interval" in request.GET:
        interval_minutes = parse_interval_minutes(request.GET.get("interval"), default=DEFAULT_RESAMPLE_MINUTES)
        request.session["resample_interval"] = interval_minutes
    else:
        interval_minutes = parse_interval_minutes(
            request.session.get("resample_interval", DEFAULT_RESAMPLE_MINUTES), default=DEFAULT_RESAMPLE_MINUTES
        )

    if "spike_factor" in request.GET:
        spike_factor = parse_spike_factor(request.GET.get("spike_factor"))
    elif "ignore_spikes" in request.GET:
        spike_factor = parse_spike_factor(request.GET.get("ignore_spikes"), default=0.0)
    else:
        spike_factor = parse_spike_factor(request.session.get("spike_factor"), default=0.0)
        if spike_factor == 0.0 and request.session.get("ignore_spikes"):
            spike_factor = 2.5
    request.session["spike_factor"] = spike_factor
    spike_ceiling = remember_spike_ceiling(request)

    compute_error = None
    fig_hourly = None
    fig_weekly = None
    fig_heat = None
    summary = None
    hourly_rows = []
    weekly_rows = []
    should_compute = bool(selected_room and selected_parameter) and (
        has_query_selection or not request.GET
    )

    if has_query_selection and not (selected_room and selected_parameter):
        compute_error = "Select both a room and a parameter."
        should_compute = False

    if should_compute:
        source = _pattern_source(
            selected_room,
            selected_parameter,
            rooms,
            parameters,
            start_date,
            end_date,
            all_data,
            interval_minutes,
            spike_factor,
            spike_ceiling,
        )
        if source is None or source.empty:
            compute_error = "No measurements in this period for that room and parameter."
        else:
            buckets = calendar_hour_means(source)
            prepared = prepare_frame(buckets)
            if prepared.empty:
                compute_error = "Not enough samples after resampling to build a pattern."
            else:
                hourly = hourly_profile(prepared)
                weekly = weekday_profile(prepared)
                heat_mean, heat_count = weekday_hour_matrices(prepared)
                summary = summarize_patterns(hourly, weekly)

                weekday_mask = prepared["weekday"] < 5
                hourly_wd = hourly_profile(prepared[weekday_mask])
                hourly_we = hourly_profile(prepared[~weekday_mask])

                unit = selected_parameter.unit or ""
                title_base = f"{selected_parameter.name} — {selected_room.name}"
                if selected_parameter.is_calculated and not selected_parameter.is_room_bound:
                    title_base = f"{selected_parameter.name} (calculated)"
                from dashboard.chart_colors import PALETTE, distinct_line_colors, pick_series_color

                series_color = pick_series_color(
                    selected_room.color,
                    selected_parameter.color,
                    prefer="parameter",
                )
                all_days_color, weekday_color, weekend_color = distinct_line_colors(
                    [series_color or PALETTE[0], PALETTE[2], PALETTE[4]]
                )
                weekly_color = series_color or PALETTE[3]

                hourly_plot = hourly.copy()
                hourly_plot["weekdays"] = hourly_wd["mean"]
                hourly_plot["weekend"] = hourly_we["mean"]
                fig_h = go.Figure()
                fig_h.add_trace(go.Scatter(
                    x=hourly_plot["hour"],
                    y=hourly_plot["mean"],
                    name="All days",
                    mode="lines+markers",
                    line=dict(color=all_days_color, width=3),
                    customdata=hourly_plot["count"],
                    hovertemplate="Hour %{x}:00<br>Mean: %{y:.2f} "
                    + unit
                    + "<br>Hours sampled: %{customdata}<extra></extra>",
                ))
                fig_h.add_trace(go.Scatter(
                    x=hourly_plot["hour"],
                    y=hourly_plot["weekdays"],
                    name="Mon–Fri",
                    mode="lines+markers",
                    line=dict(color=weekday_color, width=3),
                    hovertemplate="Hour %{x}:00<br>Weekdays: %{y:.2f} "
                    + unit
                    + "<extra></extra>",
                ))
                fig_h.add_trace(go.Scatter(
                    x=hourly_plot["hour"],
                    y=hourly_plot["weekend"],
                    name="Sat–Sun",
                    mode="lines+markers",
                    line=dict(color=weekend_color, width=3),
                    hovertemplate="Hour %{x}:00<br>Weekend: %{y:.2f} "
                    + unit
                    + "<extra></extra>",
                ))
                fig_h.update_layout(
                    title=f"Hour of day — {title_base}",
                    xaxis=dict(
                        title="Hour of day",
                        tickmode="linear",
                        dtick=1,
                        range=[-0.5, 23.5],
                    ),
                    yaxis=dict(title=unit or "Mean"),
                    height=420,
                    legend=dict(orientation="h", y=1.08),
                )
                fig_h = apply_dark_theme(fig_h, animate=False)
                fig_h.update_traces(line_color=all_days_color, selector=dict(name="All days"))
                fig_h.update_traces(line_color=weekday_color, selector=dict(name="Mon–Fri"))
                fig_h.update_traces(line_color=weekend_color, selector=dict(name="Sat–Sun"))
                fig_hourly = fig_h.to_html(full_html=False, include_plotlyjs="cdn")

                fig_w = go.Figure()
                fig_w.add_trace(go.Scatter(
                    x=weekly["day_name"],
                    y=weekly["mean"],
                    mode="lines+markers",
                    line=dict(color=weekly_color, width=3),
                    customdata=weekly["count"],
                    hovertemplate="%{x}<br>Mean: %{y:.2f} "
                    + unit
                    + "<br>Hours sampled: %{customdata}<extra></extra>",
                    name="Mean",
                ))
                fig_w.update_layout(
                    title=f"Day of week — {title_base}",
                    xaxis=dict(
                        title="",
                        categoryorder="array",
                        categoryarray=[
                            "Monday", "Tuesday", "Wednesday", "Thursday",
                            "Friday", "Saturday", "Sunday",
                        ],
                    ),
                    yaxis=dict(title=unit or "Mean"),
                    height=380,
                    showlegend=False,
                )
                fig_w = apply_dark_theme(fig_w, animate=False)
                fig_w.update_traces(line_color=weekly_color)
                fig_weekly = fig_w.to_html(full_html=False, include_plotlyjs="cdn")

                z = heat_mean.values.astype(float)
                nmat = heat_count.values
                fig_m = go.Figure(
                    data=go.Heatmap(
                        z=z,
                        x=list(heat_mean.columns),
                        y=list(heat_mean.index),
                        customdata=nmat,
                        colorscale="YlOrRd",
                        hovertemplate="%{y} %{x}:00<br>Mean: %{z:.2f} "
                        + unit
                        + "<br>Hours sampled: %{customdata}<extra></extra>",
                        colorbar=dict(title=unit or "mean"),
                    )
                )
                fig_m.update_layout(
                    title=f"Weekday × hour — {title_base}",
                    xaxis=dict(title="Hour of day", dtick=1, side="bottom"),
                    yaxis=dict(title="", autorange="reversed"),
                    height=420,
                )
                fig_m = apply_dark_theme(fig_m, animate=False)
                fig_m.update_traces(
                    hovertemplate="%{y} %{x}:00<br>Mean: %{z:.2f} "
                    + unit
                    + "<br>Hours sampled: %{customdata}<extra></extra>"
                )
                fig_heat = fig_m.to_html(full_html=False, include_plotlyjs=False)

                def _fmt(val, decimals):
                    if val is None or (isinstance(val, float) and np.isnan(val)):
                        return "—"
                    return f"{val:.{decimals}f}"

                decimals = getattr(selected_parameter, "format_decimals", 2) or 2
                hourly_rows = [
                    {
                        "hour": f"{int(row.hour):02d}:00",
                        "mean": _fmt(row.mean, decimals),
                        "std": _fmt(row.std, decimals),
                        "count": int(row.count),
                    }
                    for row in hourly.itertuples()
                ]
                weekly_rows = [
                    {
                        "day": row.day_name,
                        "mean": _fmt(row.mean, decimals),
                        "std": _fmt(row.std, decimals),
                        "count": int(row.count),
                    }
                    for row in weekly.itertuples()
                ]

                if request.GET.get("format") == "csv":
                    response = HttpResponse(content_type="text/csv")
                    safe_room = "".join(
                        c if c.isalnum() or c in "-_" else "_"
                        for c in selected_room.name.replace(" ", "_")
                    )
                    safe_param = "".join(
                        c if c.isalnum() or c in "-_" else "_"
                        for c in selected_parameter.name.replace(" ", "_")
                    )
                    response["Content-Disposition"] = (
                        f'attachment; filename="patterns_{safe_room}_{safe_param}.csv"'
                    )
                    heat_mean.to_csv(response, float_format="%.4f")
                    return response

    period_label = "all data" if all_data else None
    if not period_label and start_date and end_date:
        period_label = (
            f"{timezone.localtime(start_date).strftime('%d %b %Y')} – "
            f"{timezone.localtime(end_date).strftime('%d %b %Y')}"
        )

    def _card_fmt(val):
        if val is None:
            return "—"
        decimals = getattr(selected_parameter, "format_decimals", 1) if selected_parameter else 1
        decimals = 1 if decimals is None else decimals
        return f"{val:.{decimals}f}"

    context = {
        "rooms": rooms,
        "parameters": parameters,
        "selected_room_id": selected_room_id,
        "selected_parameter_id": selected_parameter_id,
        "selected_room": selected_room,
        "selected_parameter": selected_parameter,
        "start": start_date,
        "end": end_date,
        "start_date": context_start,
        "end_date": context_end,
        "all_data": all_data,
        "spike_factor": spike_factor,
        "spike_ceiling": format_spike_ceiling(spike_ceiling),
        "interval": interval_minutes,
        "fig_hourly": fig_hourly,
        "fig_weekly": fig_weekly,
        "fig_heat": fig_heat,
        "summary": summary,
        "hourly_rows": hourly_rows,
        "weekly_rows": weekly_rows,
        "compute_error": compute_error,
        "has_query_selection": has_query_selection,
        "period_label": period_label,
        "unit": (selected_parameter.unit if selected_parameter else "") or "",
        "card_overall": _card_fmt(summary["overall_mean"]) if summary else "—",
        "card_peak_hour_val": _card_fmt(summary["peak_hour_value"]) if summary else "—",
        "card_quiet_hour_val": _card_fmt(summary["quiet_hour_value"]) if summary else "—",
        "card_peak_day_val": _card_fmt(summary["peak_day_value"]) if summary else "—",
        "card_quiet_day_val": _card_fmt(summary["quiet_day_value"]) if summary else "—",
    }
    return render(request, "dashboard/patterns.html", context)


def differential_pressure_view(request):
    pressure_param = Parameter.objects.filter(id=11).first()

    sensors = Sensor.objects.filter(
        parameter=pressure_param
    ).select_related('room') if pressure_param else Sensor.objects.none()

    context = {
        'sensors': sensors,
        'pressure_parameter': pressure_param,
    }
    return render(request, 'dashboard/differential_pressure.html', context)
    
    from django.db import models

def get_last_voc_states(request, sensor):
    data = {}
    return JsonResponse(data)

    

    
    try:
        data['state0'] = Measurement.objects.filter(parameter__identifier="voc_index_state0").filter(timestamp__gte=datetime.now()-timedelta(minutes=10)).filter(sensor__name__icontains=sensor).values('value', 'timestamp').order_by('-id')[0]
        data['state1'] = Measurement.objects.filter(parameter__identifier="voc_index_state1").filter(timestamp__gte=datetime.now()-timedelta(minutes=10)).filter(sensor__name__icontains=sensor).values('value', 'timestamp').order_by('-id')[0]
    except:
        pass
    
    from django.http import JsonResponse
    return JsonResponse(data)


def debug_mqtt(request):
    """Debug page for MQTT – subscribe to topics and send messages."""
    return render(request, 'dashboard/debug_mqtt.html')


def serial_monitor(request):
    """ESP32 serial monitor – Web Serial API COM port message log."""
    return render(request, 'dashboard/serial_monitor.html')


def _normalize_match_text(text):
    """Lowercase and treat comma as decimal point (PM2,5 == PM2.5)."""
    return (text or '').lower().replace(',', '.')


_SLO_CASE_SUFFIXES = (
    'ami', 'ama', 'oma', 'ema', 'ah', 'am', 'ih', 'im',
    'je', 'ja', 'ju', 'ji', 'o', 'e', 'i', 'a', 'u',
)


def _inflected_forms(word):
    """Nominative plus common Slovenian case endings for a single token."""
    word = _normalize_match_text(word).strip()
    forms = {word}
    if not word or any(ch.isdigit() for ch in word) or len(word) <= 3:
        return forms
    stem = word[:-1] if word[-1] in 'aeiou' else word
    if len(stem) < 3:
        return forms
    for suffix in _SLO_CASE_SUFFIXES:
        forms.add(stem + suffix)
    return forms


def detect_rooms_and_parameters(text, rooms, parameters):
    """Find rooms/parameters whose names appear in title or description.

    Longest names win so "Dnevna soba" is not also matched as "Soba".
    Matches are case-insensitive tokens, including Slovenian case endings
    (kuhinja / kuhinji). Parameter identifier is also considered (pm25, co2).
    """
    import re

    haystack = _normalize_match_text(text)
    if not haystack.strip():
        return [], []

    def find_span(labels):
        """Return (start, end) of the earliest non-overlapping match for labels."""
        best = None
        for raw in labels:
            raw = _normalize_match_text(raw).strip()
            if len(raw) < 2 or raw.isdigit():
                continue
            words = raw.split()
            word_forms = [_inflected_forms(w) for w in words]
            pos = 0
            span_start = None
            span_end = None
            ok = True
            for forms in word_forms:
                found = None
                for form in sorted(forms, key=len, reverse=True):
                    pattern = r'(?<!\w)' + re.escape(form) + r'(?!\w)'
                    match = re.search(pattern, haystack[pos:])
                    if not match:
                        continue
                    abs_start = pos + match.start()
                    abs_end = pos + match.end()
                    if found is None or abs_start < found[0]:
                        found = (abs_start, abs_end)
                if not found:
                    ok = False
                    break
                if span_start is None:
                    span_start = found[0]
                span_end = found[1]
                pos = found[1]
            if ok and span_start is not None:
                cand = (span_start, span_end)
                if best is None or cand[0] < best[0] or (cand[0] == best[0] and cand[1] > best[1]):
                    best = cand
        return best

    def collect(items, extra_attr=None):
        ranked = sorted(items, key=lambda o: -len(o.name))
        matched = []
        occupied = []
        for obj in ranked:
            labels = [obj.name]
            extra = getattr(obj, extra_attr, None) if extra_attr else None
            if extra:
                labels.append(extra)
            span = find_span(labels)
            if not span:
                continue
            start, end = span
            if any(start < occ_end and end > occ_start for occ_start, occ_end in occupied):
                continue
            occupied.append((start, end))
            matched.append(obj)
        return matched

    return collect(rooms), collect(parameters, extra_attr='identifier')


def _merge_unique(primary, extra):
    """Preserve primary order, then append extras not already present."""
    seen = {obj.id for obj in primary}
    merged = list(primary)
    for obj in extra:
        if obj.id not in seen:
            seen.add(obj.id)
            merged.append(obj)
    return merged


def event_create(request):
    """Add a new Event. Supports quick (title + time) and full form modes."""
    from django.contrib import messages
    from django.shortcuts import redirect
    from parameters.models import Parameter
    from datetime import datetime as dt
    import json

    rooms = list(Room.objects.all().order_by('order', 'name'))
    parameters = list(Parameter.objects.all().order_by('-view_count', 'order', 'name'))
    groups = list(RoomGroup.objects.prefetch_related('rooms').order_by('name'))
    recent_events = Event.objects.prefetch_related('rooms', 'parameters').order_by('-timestamp')[:15]

    # Default timestamp: now in local timezone, formatted for datetime-local input
    now_local = timezone.localtime(timezone.now())
    default_timestamp = now_local.strftime('%Y-%m-%dT%H:%M')

    if request.method == 'POST':
        title = (request.POST.get('title') or '').strip()
        timestamp_raw = (request.POST.get('timestamp') or '').strip()
        description = (request.POST.get('description') or '').strip()
        color = (request.POST.get('color') or '#10b981').strip()
        room_ids = request.POST.getlist('rooms')
        parameter_ids = request.POST.getlist('parameters')
        mode = request.POST.get('mode', 'quick')

        errors = []
        if not title:
            errors.append('Event title is required.')
        if not timestamp_raw:
            errors.append('Date and time are required.')

        event_ts = None
        if timestamp_raw:
            # datetime-local yields "YYYY-MM-DDTHH:MM" (no timezone)
            try:
                if 'T' in timestamp_raw:
                    naive = dt.strptime(timestamp_raw[:16], '%Y-%m-%dT%H:%M')
                else:
                    naive = dt.strptime(timestamp_raw[:16], '%Y-%m-%d %H:%M')
                event_ts = timezone.make_aware(naive, timezone.get_current_timezone())
            except (ValueError, TypeError):
                errors.append('Invalid date and time format.')

        # Validate color as simple hex
        if color and not (color.startswith('#') and len(color) in (4, 7)):
            color = '#10b981'

        if errors:
            for err in errors:
                messages.error(request, err)
        else:
            event = Event.objects.create(
                title=title,
                timestamp=event_ts,
                description=description,
                color=color or '#10b981',
            )

            linked_rooms = []
            linked_params = []
            detected_rooms, detected_params = detect_rooms_and_parameters(
                f'{title} {description}', rooms, parameters
            )
            checked_rooms = list(Room.objects.filter(id__in=room_ids)) if room_ids else []
            checked_params = list(Parameter.objects.filter(id__in=parameter_ids)) if parameter_ids else []
            linked_rooms = _merge_unique(detected_rooms, checked_rooms)
            linked_params = _merge_unique(detected_params, checked_params)

            if linked_rooms:
                event.rooms.set(linked_rooms)
            if linked_params:
                event.parameters.set(linked_params)

            when = timezone.localtime(event.timestamp).strftime('%d.%m.%Y %H:%M')
            msg = f'Event "{event.title}" saved ({when}).'
            extras = []
            if linked_rooms:
                extras.append('rooms: ' + ', '.join(r.name for r in linked_rooms))
            if linked_params:
                extras.append('parameters: ' + ', '.join(p.name for p in linked_params))
            if extras:
                msg += ' Linked — ' + '; '.join(extras) + '.'
            messages.success(request, msg)
            # Stay on page for quick successive adds (esp. mobile)
            return redirect('event_create')

    context = {
        'rooms': rooms,
        'parameters': parameters,
        'groups': groups,
        'groups_json': json.dumps([
            {
                'id': group.id,
                'name': group.name,
                'room_ids': [room.id for room in sorted(group.rooms.all(), key=lambda room: (room.order, room.name))],
            }
            for group in groups
        ]),
        'recent_events': recent_events,
        'default_timestamp': default_timestamp,
        'detect_catalog': json.dumps({
            'rooms': [{'id': r.id, 'name': r.name} for r in rooms],
            'parameters': [
                {'id': p.id, 'name': p.name, 'identifier': p.identifier}
                for p in parameters
            ],
        }, ensure_ascii=False),
        'color_presets': [
            ('#10b981', 'Green'),
            ('#3b82f6', 'Blue'),
            ('#f59e0b', 'Orange'),
            ('#ef4444', 'Red'),
            ('#a855f7', 'Purple'),
            ('#06b6d4', 'Cyan'),
            ('#eab308', 'Yellow'),
            ('#f43f5e', 'Pink'),
        ],
    }
    return render(request, 'dashboard/event_form.html', context)
