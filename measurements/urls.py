from django.urls import path

from measurements.api import export_catalog, export_measurements

urlpatterns = [
    path("", export_measurements, name="export_measurements"),
    path("catalog/", export_catalog, name="export_measurements_catalog"),
]
