"""Verify site-area components read directly from saved use-permit scans."""
import csv
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from permit_area_report import read_area

TEST_FILES = PROJECT / "test_files"
FIXTURES = TEST_FILES / "use_permit_area_ocr"
EXPECTED = {
    FIXTURES / "054.使...0501-page-1.jpg": ("395.813",),
    FIXTURES / "054.使...0068-page-1.jpg": ("302.416",),
    FIXTURES / "055.使...0983-page-1.jpg": ("500.3325",),
    FIXTURES / "057.使...0342-page-1.jpg": ("112.8502",),
    FIXTURES / "058.使...1937-page-1.jpg": ("0", "105.238"),
    FIXTURES / "060.使...0095-page-1.jpg": ("0", "310.703"),
    TEST_FILES / "huaisheng_permits" / "061.使...0824-page-1.jpg": ("0", "439.69"),
    TEST_FILES / "060.使...1116.jpg": ("30.43", "108.35"),
}


class PermitAreaOCRTest(unittest.TestCase):
    def test_saved_use_permit_areas(self):
        for scan, expected in EXPECTED.items():
            with self.subTest(scan=scan.name):
                components, complete, evidence = read_area(scan)
                self.assertTrue(complete, evidence)
                self.assertEqual(components, [Decimal(value) for value in expected], evidence)

    def test_parcel_260_area_from_ocr(self):
        scan = FIXTURES / "055.使...0228-page-1.jpg"
        components, complete, evidence = read_area(scan)
        self.assertIn("基地面積", evidence)
        self.assertTrue(complete, evidence)
        self.assertEqual(components, [Decimal("299.772")], evidence)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            use = root / "中正區-臨沂段-三小段-260" / "use"
            use.mkdir(parents=True)
            (use / scan.name).symlink_to(scan)
            output = root / "areas.csv"
            subprocess.run(
                [sys.executable, str(PROJECT / "permit_area_report.py"),
                 "--zoning", str(PROJECT / "test" / "parcel_zoning.csv"),
                 "--scans", str(root), "--out", str(output)],
                check=True, capture_output=True, text=True,
            )
            with output.open(encoding="utf-8-sig", newline="") as file:
                row = next(row for row in csv.DictReader(file) if row["parcel_number"] == "260")
        self.assertEqual(row["use_permit_land_area_m2"], "299.772")
        self.assertEqual(row["area_source"], "ocr")


if __name__ == "__main__":
    unittest.main(verbosity=2)
