"""Read an actual UDD map label through the screenshot OCR entry point."""
from pathlib import Path
import subprocess
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]


class ConstructionMapOCRTest(unittest.TestCase):
    def test_parcel_583_map_screenshot(self):
        image = PROJECT / "test_files" / "construction_map_ocr" / "huaisheng-583.png"
        result = subprocess.run(
            [sys.executable, str(PROJECT / "construction_permit_ocr.py"), str(image)],
            check=True, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.stdout.splitlines(), ["057..大安.新.0083"])
