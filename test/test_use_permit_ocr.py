"""Check use-permit IDs on saved construction scans."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from use_permit_search import read_use_permit_ids

FIXTURES = PROJECT / "test_files" / "construction_ocr"
EXPECTED = {
    "053.營...0883": "054.使...0068",
    "054.營...0883": "054.使...0501",
    "054.營...1435": "055.使...0228",
    "055..大安.新.0019": "055.使...0983",
    "056..大安.新.0079": "057.使...0342",
    "057..大安.新.0083": "058.使...1931",
    "057..大安.新.0086": "058.使...1937",
    "057..大安.新.0092": "058.使...1112",
    "058..大安.新.0027": "060.使...0095",
    "059..大安.新.0040": "060.使...1116",
    "060..大安.新.0108": "061.使...0824",
    "067..大安.新.0030": "069.使...0385",
}


class UsePermitOCRTest(unittest.TestCase):
    def test_saved_construction_permits(self):
        pages = sorted(FIXTURES.glob("*.jpg"))
        self.assertEqual({page.stem.rsplit("-page-", 1)[0] for page in pages}, set(EXPECTED))
        with TemporaryDirectory(prefix="construction-ocr-test-") as cache:
            for construction, expected in EXPECTED.items():
                with self.subTest(construction=construction):
                    matching_pages = [page for page in pages if page.name.startswith(f"{construction}-page-")]
                    found = {permit for page in matching_pages
                             for permit in read_use_permit_ids(page, cache=cache)}
                    self.assertEqual(found, {expected})


if __name__ == "__main__":
    unittest.main(verbosity=2)
