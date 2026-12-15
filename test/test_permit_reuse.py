"""Verify that already saved permit IDs can be reused without opening the viewers."""
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from construction_permit_download import download_permit
from official_permit_records import search_records
from permit_storage import page_inventory, permit_destinations, save_permit_pages

CONSTRUCTION = "055..大安.新.0019"
USE = "054.使...0068"
SOURCE = ("中正區", "臨沂段", "三小段", "259")
DESTINATION = ("中正區", "臨沂段", "三小段", "258")


class PermitReuseTest(unittest.TestCase):
    def test_construction_reuses_legacy_scan(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, = permit_destinations(root, CONSTRUCTION, [SOURCE])
            target, = permit_destinations(root, CONSTRUCTION, [DESTINATION])
            source.mkdir(parents=True)
            fixture = PROJECT / "test_files" / "construction_ocr" / f"{CONSTRUCTION}-page-1.jpg"
            shutil.copyfile(fixture, source / fixture.name)
            opener = Mock()
            download_permit(opener, CONSTRUCTION, root, parcels=[DESTINATION])
            opener.open.assert_not_called()
            self.assertEqual((target / fixture.name).read_bytes(), fixture.read_bytes())

    def test_use_reuses_all_pages_and_ignores_interrupted_copy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "existing" / "use"
            incomplete = root / "interrupted" / "use"
            target = root / "new-parcel" / "use"
            image = (PROJECT / "test_files" / "use_permit_area_ocr" / f"{USE}-page-1.jpg").read_bytes()
            save_permit_pages(USE, [("jpg", image), ("jpg", image)], [source, incomplete])
            (incomplete / f"{USE}-page-2.jpg").unlink()
            self.assertEqual(page_inventory(incomplete, USE), [])
            with patch("playwright.sync_api.sync_playwright", side_effect=AssertionError("viewer opened")):
                self.assertTrue(search_records([(USE, ("054", "使", "", "", "0068"), [target])]))
            pages = page_inventory(target, USE)
            self.assertEqual(len(pages), 2)
            self.assertTrue(all(page.read_bytes() == image for page in pages))


if __name__ == "__main__":
    unittest.main(verbosity=2)
