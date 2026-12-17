"""Re-read faded year and serial fields on use-permit stamps."""
from collections import Counter
import re

from PIL import Image, ImageOps
import numpy as np

from vision_image_ocr import read_text


def recover_form_stamp(path, lines):
    """Retry damaged top stamps and shorthand in a labeled permit field."""
    anchors = []
    for line in lines:
        text = "".join(line["text"].split())
        x, y, width = (line[key] for key in ("x", "y", "width"))
        if y > 0.90 and (stamp := re.fullmatch(r"([0-9])使[字守宁亭]", text)):
            fragments = {item["text"] for item in lines if x < item["x"] < x + 0.24
                         and abs(item["y"] - y) < 0.018 and re.fullmatch(r"[0-9]{3}", item["text"])}
            if len(fragments) == 1:
                serial = fragments.pop()
                pattern = rf"([0-9]{{1,2}}{stamp[1]})使[字守宁亭第:、]*(\d{serial})"
                # The shortened OCR observation stops near 使. Include the serial to its right.
                bounds = (x - width / 2 - 0.0056, 1 - y - 0.022,
                          x + 2.13 * width, 1 - y + 0.015)
                anchors.append((tuple(round(edge, 3) for edge in bounds), pattern, True))
        elif stamp := re.fullmatch(r"([0-9])使([0-9]{4})", text):
            if any(item["text"] == "使用執照" and 0 < x - item["x"] < 0.25
                   and abs(y - item["y"]) < 0.04 for item in lines):
                bounds = (x - width / 2 - 0.001, 1 - y - 0.024,
                          x + width / 2 - 0.013, 1 - y + 0.026)
                anchors.append((bounds, rf"({stamp[1]}[0-9])使({stamp[2]})", False))
    if not anchors:
        return []

    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    w, h = image.size
    results = set()
    for bounds, pattern, top_stamp in anchors:
        crop = image.crop(tuple(round(v * size) for v, size in zip(bounds, (w, h, w, h))))
        votes = Counter()
        for channel in ("L", "B"):
            band = ImageOps.autocontrast(crop.convert("L") if channel == "L" else crop.getchannel(channel))
            pixels = np.array(band)
            for row in np.flatnonzero((pixels < 150).mean(axis=1) > 0.70):
                pixels[row] = np.maximum(pixels[max(0, row - 3)], pixels[min(len(pixels) - 1, row + 3)])
            cleaned = Image.fromarray(pixels)
            for variant, threshold in ((band, 0), (band, 165), (band, 200), (cleaned, 0), (cleaned, 165)):
                if threshold:
                    variant = variant.point(lambda value: 0 if value < threshold else 255)
                resampling = Image.Resampling.BICUBIC if top_stamp else Image.Resampling.LANCZOS
                enlarged = variant.resize((variant.width * 4, variant.height * 4), resampling)
                for angle in (-12, 0, 10, 20):
                    rotated = enlarged.rotate(angle, expand=True, fillcolor=255)
                    hits = set()
                    for text, _, _ in read_text(ImageOps.expand(rotated, 25, fill=255), ["zh-Hant", "en-US"]):
                        if match := re.fullmatch(pattern, text):
                            year, serial = match.groups()
                            # A leading stroke from the stamp border can look like a 1.
                            if top_stamp and len(year) == 3 and year.startswith("1"):
                                year = year[1:]
                            hits.add(f"{int(year):03}.使...{serial}")
                    votes.update(hits)
        stable = [permit for permit, count in votes.items() if count >= 2]
        if len(stable) == 1:
            results.add(stable[0])
    return sorted(results)


def recover_stamp_year(path, lines):
    references = set()
    for label in lines:
        if "".join(label["text"].split()).lstrip("-–—") != "使字" or label["y"] >= 0.25 or not label.get("width"):
            continue
        serials = {
            serial for line in lines
            if 0.04 < line["x"] - label["x"] < 0.30
            and abs(line["y"] - label["y"]) < label["height"] * 0.5
            and re.fullmatch(r"[0-9]{4}", serial := "".join(line["text"].split()))
        }
        if len(serials) != 1:
            continue
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
        width, height = image.size
        left = (label["x"] - label["width"] / 2) * width
        bottom = (1 - label["y"] + label["height"] / 2) * height
        unit = label["height"] * height
        crop = image.crop((
            round(left - 1.16 * unit), round(bottom - 0.75 * unit),
            round(left - 0.03 * unit), round(bottom + 0.16 * unit),
        ))
        votes = Counter()
        # Blue-channel contrast suppresses the stamp border around the dark ink.
        for source, threshold, angles in [(crop.convert("L"), 130, (-7, 0)),
                                          (crop.getchannel("B"), 160, (-15, -7, 0))]:
            band = ImageOps.autocontrast(source).point(lambda pixel: 0 if pixel < threshold else 255)
            band = band.resize((band.width * 5, band.height * 5))
            for angle in angles:
                rotated = band.rotate(angle, expand=True, fillcolor=255)
                padded = ImageOps.expand(rotated, 40, fill=255)
                votes.update({text for text, _, _ in read_text(padded, ["en-US"])
                              if re.fullmatch(r"[0-9]{2,3}", text)})
        years = [year for year, count in votes.items() if count >= 2]
        if len(years) == 1:
            references.add(f"{int(years[0]):03}.使...{serials.pop()}")
    return sorted(references)


def verify_split_stamp_serial(path, lines, matches):
    """Re-read a separately stamped serial before accepting the whole-page result."""
    corrected = set(matches)
    for label in lines:
        year = re.fullmatch(r"([0-9]{2,3})使字第", "".join(label["text"].split()))
        if not year or label["y"] >= 0.25:
            continue
        for line in lines:
            serial = re.fullmatch(r"([0-9]{4})號", "".join(line["text"].split()))
            if (not serial or not line.get("width") or not 0.04 < line["x"] - label["x"] < 0.30
                    or abs(line["y"] - label["y"]) >= label["height"] * 0.5):
                continue
            prefix = f"{int(year[1]):03}.使..."
            original = prefix + serial[1]
            if original not in matches:
                continue

            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
            width, height = image.size
            x, y, span, line_height = (line[key] for key in ("x", "y", "width", "height"))
            readings = Counter()
            # The red channel darkens cyan ink. Trim the printed 號 before digit OCR.
            for trim in (0.18, 0.21, 0.24):
                crop = image.crop((
                    round(width * (x - 0.57 * span)), round(height * (1 - y - 0.68 * line_height)),
                    round(width * (x + (0.5 - trim) * span)), round(height * (1 - y + 0.58 * line_height)),
                ))
                band = ImageOps.autocontrast(crop.getchannel("R"), cutoff=1)
                padded = ImageOps.expand(band.resize((band.width * 4, band.height * 4)), 32, fill=255)
                readings.update({text for text, _, _ in read_text(padded, ["en-US"])
                                 if re.fullmatch(r"[0-9]{4}", text)})
            stable = [number for number, count in readings.items() if count >= 2]
            if len(stable) == 1:
                corrected.discard(original)
                corrected.add(prefix + stable[0])
    return sorted(corrected)


def recover_top_stamp_serial(path):
    """Read the digits separately when a top stamp is split into OCR fragments."""
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    width, height = image.size
    lines = [(text, x, 1 - y) for text, x, y in read_text(image, ["zh-Hant", "en-US"])
             if y > 0.90]
    results = set()
    for text, x, y in lines:
        year = re.fullmatch(r"([0-9]{2,3})使[字守宁亭G]?(?:第)?", text)
        if not year:
            continue
        fragments = [(value, sx, sy) for value, sx, sy in lines
                     if re.fullmatch(r"[0-9]{3,4}", value)
                     and 0.05 < sx - x < 0.23 and abs(sy - y) < 0.014]
        if len(fragments) != 1:
            continue
        fragment, sx, sy = fragments[0]
        sx, sy = round(sx, 3), round(sy, 3)
        votes = Counter()
        for left, right, half in ((0.060, 0.069, 0.014), (0.061, 0.053, 0.016),
                                  (0.052, 0.054, 0.014)):
            crop = image.crop((round(width * (sx - left)), round(height * (sy - half)),
                               round(width * (sx + right)), round(height * (sy + half))))
            band = ImageOps.autocontrast(crop.getchannel("R"))
            padded = ImageOps.expand(band.resize((band.width * 4, band.height * 4)), 32, fill=255)
            votes.update({digits for digits, _, _ in read_text(padded, ["en-US"])
                          if re.fullmatch(r"[0-9]{4}", digits)
                          and (digits == fragment or fragment in (digits[1:], digits[:-1]))})
        stable = [serial for serial, count in votes.items() if count >= 2]
        if len(stable) == 1:
            results.add(f"{int(year[1]):03}.使...{stable[0]}")
    return sorted(results)
