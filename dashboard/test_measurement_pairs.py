"""Pair discovery must not scan every sample in the chart window."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from dashboard.bin_cache import distinct_measurement_pairs
from measurements.models import Measurement
from parameters.models import Parameter
from rooms.models import Room
from sensors.models import Sensor


class DistinctPairTests(TestCase):
    def setUp(self):
        self.kitchen = Room.objects.create(name="Kitchen")
        self.bath = Room.objects.create(name="Bath")
        self.co2 = Parameter.objects.create(identifier="co2", name="CO2", unit="ppm")
        self.temp = Parameter.objects.create(identifier="temp", name="Temperature", unit="C")
        self.avg = Parameter.objects.create(
            identifier="avg", name="Avg", unit="ppm", formula="avg(Kitchen/CO2)"
        )
        self.kitchen_sensor = Sensor.objects.create(room=self.kitchen, parameter=self.co2, name="k")
        self.bath_sensor = Sensor.objects.create(room=self.bath, parameter=self.temp, name="b")
        self.now = timezone.now().replace(microsecond=0)
        Measurement.objects.create(
            sensor=self.kitchen_sensor, parameter=self.co2, timestamp=self.now, value=400
        )
        Measurement.objects.create(
            sensor=self.kitchen_sensor,
            parameter=self.temp,
            timestamp=self.now - timedelta(minutes=5),
            value=21,
        )
        Measurement.objects.create(
            sensor=self.bath_sensor,
            parameter=self.temp,
            timestamp=self.now - timedelta(days=40),
            value=18,
        )

    def test_window_keeps_only_pairs_with_a_sample(self):
        found = distinct_measurement_pairs(self.now - timedelta(days=1), self.now)
        self.assertEqual(
            found,
            [(self.kitchen.id, self.co2.id), (self.kitchen.id, self.temp.id)],
        )

    def test_parameter_filter_is_one_index_probe_per_sensor(self):
        with self.assertNumQueries(1):
            found = distinct_measurement_pairs(
                self.now - timedelta(days=34),
                self.now,
                parameter_id=self.co2.id,
            )
        self.assertEqual(found, [(self.kitchen.id, self.co2.id)])

    def test_all_data_includes_the_old_bath_sample(self):
        found = distinct_measurement_pairs(self.now - timedelta(hours=1), self.now, all_data=True)
        self.assertIn((self.bath.id, self.temp.id), found)

    def test_room_filter_ignores_other_rooms(self):
        found = distinct_measurement_pairs(
            self.now - timedelta(days=1),
            self.now,
            room_id=self.bath.id,
        )
        self.assertEqual(found, [])
