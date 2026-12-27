# Air Quality Control (AQC)

Web application for monitoring and analyzing indoor air quality.

## Features

- Manage rooms, parameters, and sensors
- Import measurements from CSV/Excel with validation
- Browse and analyze data
- Interactive charts (time trend, correlation, daily/weekly patterns, heatmap)
- Export chart data to CSV with resampling and missing-value handling
- REST API for raw measurement export (JSON or CSV)
- Several sensors in the same room

## Stack

- **Backend**: Django 6 + PostgreSQL
- **Charts**: Plotly
- **Containers**: Docker + docker-compose
- **Analysis**: pandas

## Development

```bash
docker compose up --build -d
```

App: http://localhost:8000

Admin: http://localhost:8000/admin

## Layout

- `dashboard/` — dashboard and analysis
- `import_data/` — measurement import
- `rooms/`, `parameters/`, `sensors/`, `measurements/` — core models

## Measurement export API

Stored measurements, not the resampled chart series. A call with no dates returns the last 24 hours.

- `GET /api/measurements/catalog/` — rooms, parameters, and sensors
- `GET /api/measurements/` — one row per measurement, JSON by default

Filters (repeat a parameter or separate values with commas):

- `room` — id or name
- `sensor` — id
- `parameter` — id, identifier, or name
- `start`, `end` — ISO datetime, or `YYYY-MM-DD` (end is the end of that day)
- `all=true` — do not apply the default 24-hour window
- `limit` — page size, 1 to 50000, default 5000
- `offset` — default 0
- `order` — `asc` (default) or `desc`
- `format` — `json` (default) or `csv`

```bash
curl 'http://localhost:8000/api/measurements/?room=Kitchen&parameter=co2'
curl -o measurements.csv 'http://localhost:8000/api/measurements/?parameter=co2&format=csv&all=true'
```

## Status

In active development.
