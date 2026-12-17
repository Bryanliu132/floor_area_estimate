"""Check floor numerals and representative Taipei use-permit layouts."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from permit_area_report import report
from permit_storage import parcel_directory
from taipei_zoning_batch import read_list

from use_permit_floor_ocr import parse_floor_text, read_floor_count

FIXTURES = Path(__file__).resolve().parents[1] / "test_files"
HUAISHENG = (
    (("582",), "058.使...1937", 1, 4),
    (("583",), "058.使...1931", 2, 4),
    (("585",), "057.使...0342", 1, 4),
    (("587", "587-1", "588", "588-1"), "061.使...0824", 1, 4),
    (("609", "610", "611"), "058.使...1112", 1, 4),
    (("612", "612-1"), "069.使...0385", 1, 6),
    (("613", "613-1", "614"), "058.使...0898", 1, 4),
    (("615",), "060.使...1116", 1, 6),
)

LIANYUN = (
    (("254", "255"), "054.使...0501", 1, 4),
    (("257", "258", "259"), "055.使...0983", 1, 4),
    (("260",), "055.使...0228", 1, 4),
    (("261", "262", "263"), "054.使...0068", 1, 4),
    (("264",), "060.使...0095", 1, 4),
)


class UsePermitFloorOCRTest(unittest.TestCase):
    def test_floor_notation(self):
        for text, expected in (
            ("陸層", (6, None)),
            ("六層", (6, None)),
            ("6層", (6, None)),
            ("地上拾貳層、地下貳層", (12, 2)),
            ("地下壹層／地上陸層", (6, 1)),
            ("第六層", (None, None)),
            ("住家6戶", (None, None)),
            ("4", (None, None)),
            ("地上4二層", (None, None)),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_floor_text(text), expected)

    def test_huaisheng_floor_counts_and_scan_sources(self):
        self.check_floor_counts_and_scan_sources(
            "huaisheng", HUAISHENG, missing=("584",), retried=("058.使...1931-page-1.jpg",)
        )

    def test_lianyun_floor_counts_and_scan_sources(self):
        self.check_floor_counts_and_scan_sources("lianyun", LIANYUN)

    def check_floor_counts_and_scan_sources(self, dataset, expected_permits, *, missing=(), retried=()):
        input_csv = FIXTURES / f"{dataset}.csv"
        parcels = {key[-1]: key for key in read_list(input_csv)}
        zoning = {
            (district, section + subsection, lot): {
                "section_code": "", "m2": "", "ping": "",
                "official_zone_description": "第三種住宅區",
            }
            for district, section, subsection, lot in parcels.values()
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            scans = root / "scans"
            for lots, permit, page, _ in expected_permits:
                fixtures = [path for folder in (f"{dataset}_permits", "use_permit_area_ocr")
                            for path in (FIXTURES / folder).glob(f"{permit}-page-*.jpg")]
                self.assertIn(f"{permit}-page-{page}.jpg", {path.name for path in fixtures})
                for lot in lots:
                    target = scans / parcel_directory(parcels[lot]) / "use"
                    target.mkdir(parents=True)
                    for fixture in fixtures:
                        (target / fixture.name).symlink_to(fixture)

            with patch("permit_area_report.read_zoning", return_value=(zoning, {})), patch(
                "permit_area_report.read_area", return_value=([], False, "")
            ), patch("permit_area_report.read_floor_count", wraps=read_floor_count) as ocr:
                rows = {row["parcel_number"]: row for row in report(
                    root / "zoning.csv", scans, None, parcel_input=input_csv, read_floors=True
                )}

            self.assertEqual(set(rows), set(parcels))
            self.assertEqual(set(rows), {lot for lots, *_ in expected_permits for lot in lots} | set(missing))
            for lot in missing:
                self.assertEqual(rows[lot]["floor_ocr_status"], "missing_use_permit")
                self.assertFalse(rows[lot].get("above_ground_floors"))
                self.assertFalse(rows[lot].get("floor_ocr_scan"))
            self.assertEqual(list(root.iterdir()), [scans])
            called_pages = [call.args[0].name for call in ocr.call_args_list]
            self.assertEqual(len(called_pages), len(set(called_pages)))
            self.assertTrue(set(retried).issubset(called_pages))
            for lots, permit, page, expected in expected_permits:
                stem = f"{permit}-page-{page}"
                for lot in lots:
                    with self.subTest(parcel=lot):
                        row = rows[lot]
                        self.assertEqual(row["above_ground_floors"], expected, row["floor_ocr_text"])
                        self.assertEqual(row["floor_ocr_status"], "ocr")
                        self.assertEqual(Path(row["floor_ocr_scan"]).name, f"{stem}.jpg")
