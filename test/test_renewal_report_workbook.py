"""Check that saved Taipei 115 overlap data can build a workbook offline."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from floor_area_bonus_pipeline import build_workbook
from permit_area_report import add_renewal_designations


class RenewalReportWorkbookTest(unittest.TestCase):
    def test_workbook_uses_report_designation_without_network(self):
        key = ("大安區", "懷生段", "四小段", "584")
        row = {"district": key[0], "section": key[1] + key[2], "parcel_number": key[3],
               "cadastral_land_area_m2": "113", "zone": "第三種住宅區", "use_permit_id": ""}
        with patch("permit_area_report.parcel_designations", return_value={key: ("Outside", 0, "")}) as lookup:
            add_renewal_designations([row])
        self.assertEqual(tuple(lookup.call_args.args[0]), (key,))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            parcels = root / "parcels.csv"
            parcels.write_text("行政區,地段,地號\n大安區,懷生段四小段,05840000\n", encoding="utf-8")
            report = root / "parcel_land_area.csv"
            with report.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row.keys())
                writer.writeheader()
                writer.writerow(row)
            output = root / "estimate.xlsx"
            with patch("socket.getaddrinfo", side_effect=AssertionError("Workbook tried to use the network")):
                build_workbook(report, output, parcels)
            review = load_workbook(output)["Bonus Review"]
            self.assertEqual(review["W2"].value, "Outside")
            self.assertEqual(review["AH2"].value, 0)
