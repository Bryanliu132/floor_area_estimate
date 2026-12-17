"""Check use-permit IDs on saved construction scans."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from use_permit_search import read_use_permit_ids, retrieve_use_permits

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
    def test_reads_pages_in_order_and_stops_after_first_id(self):
        folder = Path("parcel/construction")
        first = folder / "permit-page-1.jpg"
        second = folder / "permit-page-2.jpg"
        tenth = folder / "permit-page-10.jpg"
        permit = "058.使...1937"
        with patch("use_permit_search.read_use_permit_ids", side_effect=[[], [permit]]) as ocr, \
             patch("use_permit_search.download_use_permits", return_value=True) as download:
            self.assertTrue(retrieve_use_permits([tenth, second, first], require_each=True))
        self.assertEqual([call.args[0] for call in ocr.call_args_list], [first, second])
        download.assert_called_once_with({permit: {folder.parent / "use"}}, captcha_in_terminal=False)

    def test_conflicting_readings_wait_for_an_unambiguous_page(self):
        pages = [Path(f"parcel/construction/permit-page-{n}.jpg") for n in (1, 2)]
        correct = "060.使...0095"
        conflicting = [correct, "060.使...6095"]
        for second, expected in (([correct], True), ([], False)):
            with self.subTest(second=second), patch(
                "use_permit_search.read_use_permit_ids", side_effect=[conflicting, second]
            ), patch("use_permit_search.download_use_permits", return_value=True) as download:
                self.assertEqual(retrieve_use_permits(pages, require_each=True), expected)
                if expected:
                    download.assert_called_once_with({correct: {Path("parcel/use")}}, captcha_in_terminal=False)
                else:
                    download.assert_not_called()

    def test_parcel_264_download_variant_reaches_official_search(self):
        self.check_download_variant("中正區-臨沂段-三小段-264", "058..大安.新.0027", "060", "0095")

    def test_parcel_615_download_variant_reaches_official_search(self):
        self.check_download_variant("大安區-懷生段-四小段-615", "059..大安.新.0040", "060", "1116")

    def check_download_variant(self, parcel_name, construction_id, year, serial):
        fixture = FIXTURES.with_name("construction_ocr_variants") / f"{construction_id}-page-1.jpg"
        self.assertTrue(fixture.is_file())
        with TemporaryDirectory(prefix="permit-download-test-") as directory:
            parcel = Path(directory) / parcel_name
            construction = parcel / "construction"
            construction.mkdir(parents=True)
            scan = construction / fixture.name
            scan.symlink_to(fixture)
            with patch("use_permit_search.search_records", return_value=True) as search:
                self.assertTrue(retrieve_use_permits([scan], require_each=True))
            search.assert_called_once_with(
                [(f"{year}.使...{serial}", (year, "使", "", "", serial), [parcel / "use"])],
                captcha_in_terminal=False,
            )

    def test_shifted_resized_and_recompressed_scans(self):
        variants = FIXTURES.with_name("construction_ocr_variants")
        cases = (
            (variants, "058..大安.新.0027", "resize"),
            (variants, "058..大安.新.0027", "shift"),
            (FIXTURES, "057..大安.新.0083", "shift"),
            (FIXTURES, "057..大安.新.0086", "jpeg"),
            (FIXTURES, "053.營...0883", "resize"),
            (variants, "059..大安.新.0040", "jpeg"),
        )
        with TemporaryDirectory(prefix="construction-variants-") as directory:
            for folder, permit, transform in cases:
                with self.subTest(permit=permit, transform=transform):
                    source = next(iter(sorted(folder.glob(f"{permit}-page-*.jpg"))))
                    with Image.open(source) as scan:
                        image = scan.convert("RGB")
                    if transform == "resize":
                        size = tuple(round(side * .95) for side in image.size)
                        image = image.resize(size, Image.Resampling.LANCZOS)
                    elif transform == "shift":
                        image = ImageOps.expand(image, (3, 2, 0, 0), fill=image.getpixel((0, 0)))
                    target = Path(directory) / source.with_suffix(".jpg" if transform == "jpeg" else ".png").name
                    image.save(target, quality=82)
                    found = read_use_permit_ids(target, cache=directory)
                    expected = [EXPECTED[permit]]
                    if permit == "059..大安.新.0040":
                        # The faintest stamp may still abstain after recompression.
                        self.assertIn(found, (expected, []))
                    else:
                        self.assertEqual(found, expected)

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
