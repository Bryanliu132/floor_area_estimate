"""Run local Apple Vision OCR on map labels and permit scans."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

VISION_SCRIPT = Path(__file__).with_name("permit_vision.swift")


def recognize_image(image, *, document=False, handwritten=False, stamp_header=False, show_text=False, cache=None):
    if cache is None:
        with tempfile.TemporaryDirectory(prefix="taipei-permit-ocr-") as directory:
            return recognize_image(image, document=document, handwritten=handwritten, stamp_header=stamp_header, show_text=show_text, cache=directory)
    command = ["swift", "-module-cache-path", str(cache), str(VISION_SCRIPT), str(image)]
    if stamp_header:
        command.append("--stamp-header")
    elif handwritten:
        command.append("--handwritten")
    elif document:
        command.append("--document")
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    passes = json.loads(result.stdout)
    if show_text:
        for lines in passes:
            print(" | ".join(line["text"] for line in lines), file=sys.stderr)
    return passes
