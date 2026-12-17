"""Compare parcel and permit outputs against the Lianyun and Huaisheng reference CSVs."""
import csv
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from construction_permit_download import parcel_permits
from permit_area_report import report
from permit_storage import parcel_directory
from taipei_zoning_batch import read_list
from use_permit_search import read_use_permit_ids, retrieve_use_permits

FIXTURES = PROJECT / "test_files"


def permit_key(value):
    """Use two ROC year digits and four serial digits for these reference records."""
    value = value.strip()
    if not value or value.startswith("no permit"):
        return ""
    if re.fullmatch(r"[0-9]{3}\..*\.[0-9]{4}", value):
        return f"{int(value[:3]):02}{value[-4:]}"
    if re.fullmatch(r"[0-9]{3,6}", value):
        return f"{int(value[:2]):02}{int(value[2:]):04}"
    raise ValueError(f"Invalid reference permit ID: {value!r}")


def reference_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return {
            row["parcel number"]: (
                permit_key(row["contruction id "]), permit_key(row["use id"]),
                Decimal(row["cadastral land area m2"]),
                Decimal(row["use permit land area m2"]) if row["use permit land area m2"] != "none" else None,
            )
            for row in csv.DictReader(file)
        }


def scan_groups(directories, *, use_permit=False):
    groups = {}
    for folder in directories:
        for path in sorted(folder.glob("*.jpg")):
            permit = path.stem.split("-page-")[0]
            if (".使." in permit) == use_permit and re.fullmatch(r"[0-9]{3}\..*\.[0-9]{4}", permit):
                groups.setdefault(permit_key(permit), []).append(path)
    return groups


class ParcelReferenceChecks:
    @classmethod
    def setUpClass(cls):
        cls.input_csv = FIXTURES / f"{cls.dataset}.csv"
        cls.reference = reference_rows(FIXTURES / f"{cls.dataset}_correct_values.csv")
        cls.parcels = {key[-1]: key for key in read_list(cls.input_csv)}
        cls.extra_scans = FIXTURES / f"{cls.dataset}_permits"

    def test_construction_permit_ids(self):
        for lot, (construction, _, _, _) in self.reference.items():
            with self.subTest(lot=lot):
                actual = {permit_key(permit) for permit in parcel_permits(self.parcels[lot])}
                self.assertEqual(actual, {construction} if construction else set())

    @classmethod
    @lru_cache(maxsize=None)
    def recognized_permits(cls):
        scans = scan_groups([FIXTURES / "construction_ocr", cls.extra_scans])
        with TemporaryDirectory(prefix=f"{cls.dataset}-ocr-") as directory:
            root = Path(directory)
            images = []
            for lot, (construction, _, _, _) in cls.reference.items():
                if not construction:
                    continue
                folder = root / parcel_directory(cls.parcels[lot]) / "construction"
                folder.mkdir(parents=True)
                for page in scans[construction]:
                    target = folder / page.name
                    target.symlink_to(page)
                    images.append(target)

            @lru_cache(maxsize=None)
            def read_fixture(path, cache):
                return read_use_permit_ids(path, cache=cache)

            with patch("use_permit_search.read_use_permit_ids",
                       side_effect=lambda path, cache: read_fixture(path.resolve(), cache)), \
                 patch("use_permit_search.download_use_permits", return_value=True) as download:
                if not retrieve_use_permits(sorted(images), require_each=True):
                    raise AssertionError("Use permit OCR did not complete for all construction scans.")
                download.assert_called_once()
                return {permit: {folder.parent.name for folder in folders}
                        for permit, folders in download.call_args.args[0].items()}

    def test_use_permit_ids_from_construction_scans(self):
        actual = {folder: set() for folder in map(parcel_directory, self.parcels.values())}
        for permit, folders in self.recognized_permits().items():
            for folder in folders:
                actual[folder].add(permit_key(permit))
        for lot, (_, use, _, _) in self.reference.items():
            with self.subTest(lot=lot):
                self.assertEqual(actual[parcel_directory(self.parcels[lot])], {use} if use else set())

    @classmethod
    @lru_cache(maxsize=1)
    def report_rows(cls):
        scans = scan_groups([FIXTURES / "use_permit_area_ocr", cls.extra_scans],
                            use_permit=True)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run([sys.executable, str(PROJECT / "taipei_zoning_batch.py"), str(cls.input_csv),
                            "--out", str(root)], check=True, timeout=300)
            for permit, parcels in cls.recognized_permits().items():
                for parcel in parcels:
                    folder = root / parcel / "use"
                    folder.mkdir(parents=True)
                    for page in scans[permit_key(permit)]:
                        (folder / page.name).symlink_to(page)
            return list(report(root / "parcel_zoning.csv", root, None, parcel_input=cls.input_csv))

    def test_report_parcels_and_areas(self):
        rows = self.report_rows()
        actual = {row["parcel_number"]: row for row in rows}
        self.assertCountEqual([row["parcel_number"] for row in rows], self.reference.keys())
        for lot, (_, use, cadastral, area) in self.reference.items():
            with self.subTest(lot=lot, field="cadastral land area"):
                self.assertEqual(Decimal(actual[lot]["cadastral_land_area_m2"]), cadastral)
            with self.subTest(lot=lot, field="use permit land area"):
                row = actual[lot]
                self.assertEqual(permit_key(row.get("use_permit_id", "")), use)
                value = row.get("use_permit_land_area_m2", "")
                self.assertEqual(Decimal(value) if value else None, area)



class HuaishengReferenceTest(ParcelReferenceChecks, unittest.TestCase):
    dataset = "huaisheng"


class LianyunReferenceTest(ParcelReferenceChecks, unittest.TestCase):
    dataset = "lianyun"
