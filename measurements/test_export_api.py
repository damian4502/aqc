"""Tests for the measurement export API. Database tests use the Django test DB."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone

from measurements.api import (
    export_catalog,
    export_measurements,
    measurement_to_row,
    parse_bound,
    parse_export_params,
    resolve_named_ids,
    rows_to_csv,
)
from measurements.models import Measurement
from parameters.models import Parameter
from rooms.models import Room
from sensors.models import Sensor


class ParseExportTests(SimpleTestCase):
    def setUp(self):
        self.now = timezone.make_aware(datetime(2026, 12, 27, 18, 0))

    def test_default_window_is_last_24_hours(self):
        spec = parse_export_params({}, self.now)
        self.assertIsNone(spec.error)
        self.assertEqual(spec.end, self.now)
        self.assertEqual(spec.start, self.now - timedelta(hours=24))
        self.assertEqual(spec.limit, 5000)
        self.assertEqual(spec.order, "asc")
        self.assertEqual(spec.export_format, "json")

    def test_all_drops_the_default_window(self):
        spec = parse_export_params({"all": "true"}, self.now)
        self.assertIsNone(spec.start)
        self.assertIsNone(spec.end)

    def test_start_without_end_runs_until_now(self):
        spec = parse_export_params({"start": "2026-12-01T08:30"}, self.now)
        self.assertEqual(spec.end, self.now)
        self.assertEqual(spec.start.hour, 8)
        self.assertEqual(spec.start.minute, 30)

    def test_date_only_end_is_end_of_day(self):
        end = parse_bound("2026-12-01", is_end=True)
        start = parse_bound("2026-12-01", is_end=False)
        self.assertEqual(end.hour, 23)
        self.assertEqual(end.minute, 59)
        self.assertEqual(end.second, 59)
        self.assertEqual(start.hour, 0)
        self.assertTrue(timezone.is_aware(end))

    def test_rejects_bad_input(self):
        self.assertEqual(parse_export_params({"start": "nope"}, self.now).error, "Invalid start")
        self.assertEqual(parse_export_params({"end": "nope"}, self.now).error, "Invalid end")
        self.assertIn(
            "start must be before end",
            parse_export_params(
                {"start": "2026-12-02T00:00", "end": "2026-12-01T00:00"},
                self.now,
            ).error,
        )
        self.assertIn("limit", parse_export_params({"limit": "0"}, self.now).error)
        self.assertIn("limit", parse_export_params({"limit": "nope"}, self.now).error)
        self.assertIn("offset", parse_export_params({"offset": "-1"}, self.now).error)
        self.assertIn("order", parse_export_params({"order": "sideways"}, self.now).error)
        self.assertIn("format", parse_export_params({"format": "xml"}, self.now).error)

    def test_repeated_and_comma_tokens(self):
        spec = parse_export_params(
            {"room": ["Kitchen", "1"], "parameter": "co2, temperature"},
            self.now,
        )
        self.assertEqual(spec.room_tokens, ["Kitchen", "1"])
        self.assertEqual(spec.parameter_tokens, ["co2", "temperature"])


class ResolveIdTests(SimpleTestCase):
    def test_matches_id_and_name(self):
        rows = [
            SimpleNamespace(id=2, name="Kitchen"),
            SimpleNamespace(id=5, name="Bedroom"),
        ]
        ids, missing = resolve_named_ids(["kitchen", "5"], rows, ("name",))
        self.assertEqual(ids, [2, 5])
        self.assertEqual(missing, [])

    def test_reports_unknown_tokens(self):
        rows = [SimpleNamespace(id=2, identifier="co2", name="CO2")]
        ids, missing = resolve_named_ids(["pm25", "9"], rows, ("identifier", "name"))
        self.assertEqual(ids, [])
        self.assertEqual(missing, ["pm25", "9"])


class RowFormatTests(SimpleTestCase):
    def test_csv_header_and_value(self):
        text = rows_to_csv(
            [
                {
                    "id": 1,
                    "timestamp": "2026-12-27T18:00:00+01:00",
                    "value": 412.5,
                    "room": "Kitchen",
                    "room_id": 3,
                    "sensor": "CO2 ceiling",
                    "sensor_id": 8,
                    "location": "ceiling",
                    "parameter": "CO2",
                    "parameter_id": 4,
                    "identifier": "co2",
                    "unit": "ppm",
                }
            ]
        )
        header = text.splitlines()[0]
        self.assertTrue(header.startswith("id,timestamp,value,room,"))
        self.assertIn("412.5", text)
        self.assertIn("co2", text)

    def test_measurement_row_uses_local_time(self):
        when = timezone.now()
        parameter = SimpleNamespace(id=4, identifier="co2", name="CO2", unit="ppm")
        room = SimpleNamespace(id=3, name="Kitchen")
        sensor = SimpleNamespace(
            id=8,
            name="CO2 ceiling",
            location="ceiling",
            room=room,
            room_id=3,
            parameter=parameter,
            parameter_id=4,
        )
        measurement = SimpleNamespace(
            id=1,
            timestamp=when,
            value=10,
            sensor=sensor,
            parameter=parameter,
        )
        row = measurement_to_row(measurement)
        self.assertEqual(row["timestamp"], timezone.localtime(when).isoformat())
        self.assertEqual(row["value"], 10.0)
        self.assertEqual(row["identifier"], "co2")


class ExportApiTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.room = Room.objects.create(name="Kitchen")
        self.other = Room.objects.create(name="Bedroom")
        self.co2 = Parameter.objects.create(identifier="co2", name="CO2", unit="ppm")
        self.temp = Parameter.objects.create(identifier="temperature", name="Temperature", unit="°C")
        self.sensor = Sensor.objects.create(
            room=self.room,
            parameter=self.co2,
            location="ceiling",
            name="CO2 ceiling",
        )
        self.other_sensor = Sensor.objects.create(
            room=self.other,
            parameter=self.temp,
            location="wall",
            name="Temp wall",
        )
        self.recent = timezone.now() - timedelta(minutes=10)
        self.old = timezone.now() - timedelta(days=10)
        Measurement.objects.create(
            sensor=self.sensor, parameter=self.co2, timestamp=self.recent, value=412.5
        )
        Measurement.objects.create(
            sensor=self.sensor, parameter=self.co2, timestamp=self.old, value=1
        )
        Measurement.objects.create(
            sensor=self.other_sensor,
            parameter=self.temp,
            timestamp=self.recent,
            value=21.5,
        )

    def _get(self, **query):
        return export_measurements(self.factory.get("/api/measurements/", query))

    def test_default_window_skips_old_rows(self):
        payload = json.loads(self._get().content)
        self.assertEqual(payload["total"], 2)
        identifiers = {row["identifier"] for row in payload["results"]}
        self.assertEqual(identifiers, {"co2", "temperature"})

    def test_filters_by_room_name_and_parameter_identifier(self):
        payload = json.loads(
            self._get(room="Kitchen", parameter="co2", all="true").content
        )
        self.assertEqual(payload["total"], 2)
        self.assertTrue(all(row["room"] == "Kitchen" for row in payload["results"]))
        self.assertEqual(payload["results"][0]["value"], 1)
        self.assertEqual(payload["results"][1]["value"], 412.5)

    def test_unknown_room_is_400(self):
        response = self._get(room="Attic")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Attic", json.loads(response.content)["error"])

    def test_pagination_next_link(self):
        payload = json.loads(self._get(all="true", limit="1", order="asc").content)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["total"], 3)
        self.assertIn("offset=1", payload["next"])
        self.assertIn("limit=1", payload["next"])

    def test_csv_download(self):
        response = self._get(parameter="co2", all="true", format="csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        self.assertEqual(response["X-Total-Count"], "2")
        body = response.content.decode("utf-8-sig")
        self.assertIn("identifier", body.splitlines()[0])
        self.assertEqual(body.count("\n"), 3)

    def test_catalog_lists_created_rows(self):
        payload = json.loads(export_catalog(self.factory.get("/api/measurements/catalog/")).content)
        self.assertEqual([room["name"] for room in payload["rooms"]], ["Bedroom", "Kitchen"])
        identifiers = {item["identifier"] for item in payload["parameters"]}
        self.assertEqual(identifiers, {"co2", "temperature"})
        self.assertEqual(len(payload["sensors"]), 2)
