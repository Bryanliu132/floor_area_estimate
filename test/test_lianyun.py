"""Run the default zoning CLI against Lianyun and save verified CSVs."""
import csv
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TEST_DIR = Path(__file__).resolve().parent
PROJECT = TEST_DIR.parent
INPUT = PROJECT / "test_files" / "lianyun.csv"


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


class LianyunTest(unittest.TestCase):
    def test_batch_outputs(self):
        filenames = ("parcel_zoning.csv", "zone_totals.csv")
        with tempfile.TemporaryDirectory(dir=TEST_DIR) as directory:
            output = Path(directory)
            subprocess.run(
                [sys.executable, str(PROJECT / "taipei_zoning_batch.py"),
                 str(INPUT), "--out", str(output)],
                check=True,
                timeout=300,
            )

            with (output / filenames[0]).open(encoding="utf-8-sig", newline="") as file:
                self.assertEqual(next(csv.reader(file)),
                                 ["Official Taipei zoning search", "https://zone.udd.gov.taipei/ZoneSearch.aspx"])
                reader = csv.DictReader(file)
                self.assertNotIn("official_zone_url", reader.fieldnames)
                parcel_rows = list(reader)
            parcel_totals = [row for row in parcel_rows if row["row_type"] == "parcel_total"]
            parcel_fields = ("行政區", "地段", "地號")
            self.assertCountEqual(
                [tuple(row[field] for field in parcel_fields) for row in parcel_totals],
                [tuple(row[field] for field in parcel_fields) for row in read_rows(INPUT)],
            )
            self.assertTrue(all(Decimal(row["m2"]) > 0 for row in parcel_totals))
            self.assertTrue(all(row["area_basis"] == "nlsc_registered" for row in parcel_rows))

            confirmed = {row["normalized_lot"] for row in parcel_totals
                         if row["zoning_status"] == "confirmed_single_zone"}
            self.assertEqual(confirmed, {str(lot) for lot in (254, 255, 257, 258, 259, 260, 261, 262, 263)})
            for row in parcel_rows:
                if row["normalized_lot"] in confirmed:
                    self.assertIn(row["row_type"], {"zone", "parcel_total"})
                    self.assertEqual(Decimal(row["percent"]), 100)
            road_review = next(row for row in parcel_totals if row["normalized_lot"] == "264")
            self.assertEqual(road_review["zoning_status"], "official_review")
            self.assertIn("是否在道路用地", road_review["official_zone_description"])

            summary = read_rows(output / filenames[1])
            self.assertEqual(summary[-1]["row_type"], "total")
            self.assertEqual(Decimal(summary[-1]["percent"]), 100)
            combined_area = Decimal(summary[-1]["m2"])
            parcel_area = sum(Decimal(row["m2"]) for row in parcel_totals if row["normalized_lot"] in confirmed)
            zoning_area = sum(Decimal(row["m2"]) for row in summary[:-1])
            # Each independently rounded area can differ by up to half a unit
            # in the fourth decimal place.
            self.assertLessEqual(
                abs(parcel_area - combined_area), Decimal("0.00005") * (len(parcel_totals) + 1)
            )
            self.assertLessEqual(
                abs(zoning_area - combined_area), Decimal("0.00005") * len(summary)
            )

            for filename in filenames:
                (output / filename).replace(TEST_DIR / filename)


if __name__ == "__main__":
    unittest.main()
