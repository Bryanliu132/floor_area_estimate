"""Guard against treating missing permits alone as evidence of vacant land."""
import unittest
from unittest.mock import patch

from shapely.geometry import box

from parcel_building_status import LIKELY_NO_BUILDING, surveyed_building_status


class ParcelBuildingStatusTest(unittest.TestCase):
    def test_center_land_use_and_no_mapped_permit(self):
        key = ("大安區", "懷生段", "四小段", "584")
        road = ("030505", "道路相關設施", "2023-10")
        building = ("050302", "兼商業使用住宅", "2023-10")
        for survey, permits, expected in (
            (road, set(), LIKELY_NO_BUILDING),
            (road, {"059..大安.新.0040"}, "needs_review"),
            (building, set(), "needs_review"),
        ):
            with self.subTest(survey=survey, permits=permits), patch(
                "parcel_building_status.cadastral_boundary", return_value=box(0, 0, 1, 1)
            ), patch("parcel_building_status.land_use_at", return_value=survey) as land_use, patch(
                "parcel_building_status.parcel_permits", return_value=permits
            ):
                reading = surveyed_building_status(key)
                land_use.assert_called_once_with(0.5, 0.5)
                self.assertEqual(reading["building_status"], expected)
                self.assertEqual(reading["nlsc_land_use_survey_month"], "2023-10")
