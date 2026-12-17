"""Read use-permit site areas and join them to a parcel zoning CSV."""
import argparse
from collections import Counter, defaultdict
import csv
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
import sys

import numpy as np
from PIL import Image, ImageOps

from parcel_building_status import surveyed_building_status
from permit_storage import parcel_directory
from taipei_parcel_zoning import read_parcel_zoning
from nlsc_cadastral import registered_area, section_code
from taipei_zoning_batch import read_list
from taipei_renewal_designation import parcel_designations
from vision_image_ocr import read_text
from use_permit_floor_ocr import read_floor_count

AREA_NUMBER = re.compile(r"[0-9]{1,7}[.,][0-9]{2,4}")
PERMIT_NAME = re.compile(r"(?P<permit>[0-9]{3}\.使\.{3}[0-9]{4})(?:-page-[0-9]+)?$", re.I)
SQUARE_METERS_TO_PING = Decimal("0.3025")
OUTPUT_FIELDS = (
    "parcel_number", "district", "section", "section_code", "zone",
    "cadastral_land_area_m2", "cadastral_land_area_ping", "cadastral_area_source",
    "mapped_land_area_m2", "mapped_land_area_ping", "use_permit_id",
    "use_permit_area_components_m2", "use_permit_land_area_m2", "use_permit_land_area_ping",
    "area_source", "ocr_candidates_m2", "scan",
    "above_ground_floors", "basement_floors", "floor_ocr_status",
    "floor_ocr_text", "floor_ocr_scan",
    "building_status", "nlsc_land_use", "nlsc_land_use_survey_month",
    "renewal_115_designation", "renewal_115_overlap", "renewal_115_note",
)


def field_crops(lines):
    """Locate the value cells belonging to a 基地面積 label."""
    for label, x, y in lines:
        stacked = label == "面積" and any(
            token in {"基地", "𦸀地", "芸地"} and abs(x - bx) < 0.025 and 0 < by - y < 0.032
            for token, bx, by in lines
        )
        if label not in {"基地面積", "𦸀地面積", "芸地面積"} and not stacked:
            continue
        rows = {
            ("騎樓" if token == "樓騎" else token): (rx, ry) for token, rx, ry in lines
            if token in {"騎樓", "樓騎", "其他"} and 0.035 < rx - x < 0.10 and abs(ry - y) < 0.035
        }
        if rows:
            if rows.keys() != {"騎樓", "其他"} or rows["騎樓"][1] <= rows["其他"][1]:
                return []
            fields = []
            for token in ("騎樓", "其他"):
                rx, ry = rows[token]
                fields.append((token, rx + 0.034, rx + 0.22, ry))
            return fields
        if label == "基地面積":
            arcade = [rx for token, rx, ry in lines if token in {"騎樓", "樓"}
                      and 0.06 < rx - x < 0.14 and abs(ry - y) < 0.012]
            other = [(rx, ry) for token, rx, ry in lines if token.startswith(("其他", "共他"))
                     and 0.20 < rx - x < 0.38 and abs(ry - y) < 0.012]
            if len(arcade) == len(other) == 1:
                rx, ry = other[0]
                return [("騎樓", arcade[0] + 0.036, arcade[0] + 0.114, y),
                        ("其他", rx - 0.04, min(rx + 0.14, 1), ry - 0.004)]
        return [("基地面積", x + 0.029, x + 0.214, y + (0.005 if stacked else 0))]
    return []


def field_image(image, left, right, low, high):
    w, h = image.size
    return image.crop((round(w * left), round(h * (1 - high)),
                       round(w * right), round(h * (1 - low))))


def recover_area_fields(image, lines):
    for label, x, y in lines:
        if label != "基地":
            continue
        left, right, low, high = x - 0.037, x + 0.033, y - 0.022, y + 0.011
        crop = field_image(image, left, right, low, high)
        enlarged = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)
        recovered = [(text, left + cx * (right - left), low + cy * (high - low))
                     for text, cx, cy in read_text(enlarged, ["zh-Hant", "en-US"])]
        fields = field_crops(recovered + lines)
        if fields:
            return fields
    return []


def recover_degraded_area_table(image, lines):
    """Locate a two-row site-area table below the completion date on degraded copies."""
    tables = []
    for label, dx, dy in lines:
        if label not in {"竣工日期", "效工日期"}:
            continue
        for arcade, ax, ay in lines:
            if arcade not in {"騎樓", "樓騎", "防樓", "防禊"} or not (
                0 < ax - dx < 0.07 and 0.015 < dy - ay < 0.045
            ):
                continue
            for other, ox, oy in lines:
                if other in {"其他", "其色", "茶色"} and abs(ox - ax) < 0.018 and 0.010 < ay - oy < 0.028:
                    # Confirm the adjacent 面積 label before accepting a loosely read row pair.
                    crop = field_image(image, ox - 0.088, ox - 0.027, oy - 0.011, oy + 0.010)
                    enlarged = crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.LANCZOS)
                    tokens = read_text(ImageOps.expand(enlarged, 20, fill="white"), ["zh-Hant", "en-US"])
                    if any(text in {"面積", "兩積"} for text, _, _ in tokens):
                        tables.append((ox, ay, oy))
    return tables[0] if len(tables) == 1 else None


def read_two_decimal_cell(image, x, y):
    """Vote across tight crops, requiring support from exact two-decimal readings."""
    votes = Counter()
    exact_crops = Counter()
    cent = Decimal("0.01")
    for left in (0.043, 0.053, 0.063, 0.068):
        for right in (0.162, 0.168, 0.173):
            for low, high in ((-0.0055, 0.0075), (-0.0065, 0.0085)):
                bounds = tuple(round(edge, 3) for edge in (x + left, x + right, y + low, y + high))
                crop = field_image(image, *bounds).convert("L")
                band = ImageOps.autocontrast(crop, cutoff=1)
                band = band.resize((band.width * 4, band.height * 4), Image.Resampling.LANCZOS)
                readings = set()
                for angle in (-8, -4, 0, 4, 8):
                    readings.update(digits_in(band.rotate(angle, expand=True, fillcolor=255)))
                votes.update({number.quantize(cent, rounding=ROUND_HALF_UP) for number in readings})
                exact_crops.update(number for number in readings if number.as_tuple().exponent == -2)
    ranked = votes.most_common()
    if not ranked or exact_crops[ranked[0][0]] < 3:
        return None, ranked
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < 2:
        return None, ranked
    return leading_reading(ranked, 4), ranked


def digits_in(image, *, allow_slanted_one=False, allow_angular_two=False):
    values = set()
    for text, _, _ in read_text(ImageOps.expand(image, 24, fill=255), ["en-US"]):
        if allow_slanted_one and re.fullmatch(r"[0-9]+[.,][0-9]/[0-9]", text):
            text = text.replace("/", "1")
        if allow_angular_two and re.fullmatch(r"[0-9]+[.,][0-9]{2}>[0-9]", text):
            text = text.replace(">", "2")
        if AREA_NUMBER.fullmatch(text):
            values.add(Decimal(text.replace(",", ".")))
    return values


def read_field(image, left, right, y):
    votes = Counter()
    for low, high in [(-0.013, 0.013), (-0.012, 0.007)]:
        crop = field_image(image, left, right, y + low, y + high)
        for channel, threshold in [("L", 0), ("R", 0), ("R", 110), ("R", 130), ("R", 150)]:
            band = ImageOps.autocontrast(crop.convert("L") if channel == "L" else crop.getchannel("R"))
            if threshold:
                band = band.point(lambda pixel: 0 if pixel < threshold else 255)
            band = band.resize((band.width * 3, band.height * 3), Image.Resampling.LANCZOS)
            votes.update(digits_in(band))
    return votes


def arcade_has_slash(image, left, right, y):
    crop = field_image(image, left, right, y - 0.009, y + 0.009).getchannel("R")
    # Red-channel thresholding suppresses the red seal over the black pen mark.
    pixels = np.asarray(crop)
    height, width = pixels.shape
    if height < 8 or width < 20:
        return False
    dark = pixels < np.median(pixels) - 35
    x = np.arange(width)
    starts = np.arange(2, height - 2)
    window = max(12, round(width * 0.32))
    for slope in np.linspace(-0.6, 0.6, 49):
        # Printed table rules are nearly horizontal.
        if abs(slope) < 0.045:
            continue
        ys = starts[:, None] + np.rint(slope * (x - width / 2)).astype(int)
        inside = (ys >= 2) & (ys < height - 2)
        hits = dark[np.clip(ys, 0, height - 1), x] & inside
        totals = np.pad(hits.cumsum(axis=1), ((0, 0), (1, 0)))
        if np.any(totals[:, window:] - totals[:, :-window] >= window * 0.85):
            return True
    return False


def read_sealed_row(image, left, right, y):
    """Retry a single table row without the red seal or adjacent rules."""
    votes = Counter()
    for offset, trim in [(0.009, 0), (0.014, 0.012)]:
        crop = field_image(image, left + offset, right - trim, y - 0.010, y + 0.009)
        band = ImageOps.autocontrast(crop.getchannel("R"))
        for threshold in (135, 160):
            binary = band.point(lambda pixel: 0 if pixel < threshold else 255)
            binary = binary.resize((band.width * 4, band.height * 4), Image.Resampling.LANCZOS)
            for angle in (-6, 0, 6):
                votes.update(digits_in(binary.rotate(angle, expand=True, fillcolor=255)))
    return votes


def read_rotated_row(image, left, right, y):
    votes = Counter()
    for offset, height in [(-0.005, 0.010), (0, 0.010), (0, 0.014), (0.004, 0.014)]:
        crop = field_image(image, left, right, y + offset - height, y + offset + height)
        for channel in ("L", "R", "B"):
            band = ImageOps.autocontrast(crop.convert("L") if channel == "L" else crop.getchannel(channel), cutoff=1)
            band = band.resize((band.width * 4, band.height * 4), Image.Resampling.LANCZOS)
            for angle in (-7, 0, 7):
                votes.update(digits_in(band.rotate(angle, expand=True, fillcolor=255), allow_slanted_one=True))
    return votes


def read_tight_other_row(image, left, right, y):
    votes = Counter()
    # Move past the left edge of the seal and tilt the digits away from the table rule.
    for inset in (0.035, 0.036):
        crop = field_image(image, left + inset, right - 0.005, y - 0.010, y + 0.010)
        band = ImageOps.autocontrast(crop.getchannel("R"), cutoff=1)
        band = band.resize((band.width * 4, band.height * 4), Image.Resampling.LANCZOS)
        for angle in (-8, -7, -6):
            votes.update(digits_in(band.rotate(angle, expand=True, fillcolor=255), allow_slanted_one=True))
    return votes


def read_slanted_field(image, left, right, y, *, tight=False):
    if tight:
        crops = (
            field_image(image, left, right - 0.018, y - 0.024, y + 0.015),
            field_image(image, left + 0.004, right - 0.012, y - 0.021, y + 0.012),
        )
        angles = (-3, 0, 3)
    else:
        crops = (field_image(image, left + 0.011, right - 0.006, y - 0.024, y + 0.015),)
        angles = (-5, 0, 5)
    votes = Counter()
    for crop in crops:
        for source in (crop.convert("L"), crop.getchannel("R")):
            band = ImageOps.autocontrast(source)
            band = band.resize((band.width * 3, band.height * 3), Image.Resampling.LANCZOS)
            for angle in angles:
                rotated = band.rotate(angle, expand=True, fillcolor=255)
                votes.update(digits_in(rotated, allow_slanted_one=True))
    return votes


def read_four_decimal_field(image, left, right, y):
    votes = Counter()
    # Tighten the right edge to keep the printed unit out of the handwritten number.
    for dx, trim, low, high in [(-0.004, 0.044, -0.018, 0.024),
                                (0.001, 0.048, -0.020, 0.015),
                                (0.004, 0.046, -0.020, 0.015)]:
        crop = field_image(image, left + dx, right - trim, y + low, y + high)
        for source in (crop.convert("L"), crop.getchannel("R")):
            band = ImageOps.autocontrast(source).resize((crop.width * 3, crop.height * 3))
            for angle in (-10, 8):
                rotated = band.rotate(angle, expand=True, fillcolor=255)
                votes.update(number for number in digits_in(rotated, allow_angular_two=True)
                             if number.as_tuple().exponent == -4)
    return votes


def read_hooked_digits(image, left, right, y):
    """Resolve competing OCR readings of open 2s and hooked 7s using the ink shape."""
    crop = field_image(image, left + 0.020, right - 0.016, y - 0.016, y + 0.012)
    candidates = Counter()
    for cutoff in (0, 1, 2):
        band = ImageOps.autocontrast(crop.getchannel("B"), cutoff=cutoff)
        for scale in (2, 3, 4):
            enlarged = band.resize((band.width * scale, band.height * scale), Image.Resampling.LANCZOS)
            for angle in (9, 10, 11):
                candidates.update(digits_in(enlarged.rotate(angle, expand=True, fillcolor=255)))
    if len(candidates) < 2:
        return [], candidates

    # A baseline 2 has its widest stroke near the bottom, a hooked 7 near the top.
    crop = field_image(image, left + 0.012, right - 0.011, y - 0.019, y + 0.018)
    pixels = np.asarray(crop.getchannel("R"))
    shape_votes = Counter()
    for offset in (48, 49, 50):
        mask = pixels < np.median(pixels) - offset
        occupied = mask.sum(axis=0) >= 3
        spans = np.flatnonzero(np.diff(np.r_[False, occupied, False])).reshape(-1, 2)
        glyphs = [mask[:, start:end] for start, end in spans if end - start >= 5]
        if len(glyphs) != 7:
            continue
        heights = [np.ptp(np.nonzero(glyph)[0]) + 1 for glyph in glyphs]
        if heights[3] >= min(heights[:3] + heights[4:]) * 0.6:
            continue
        shapes = {}
        for index in (0, 4, 5, 6):
            glyph = glyphs[index]
            rows, columns = np.nonzero(glyph)
            relative = (rows - rows.min()) / heights[index]
            top, bottom = columns[relative < 0.30], columns[relative >= 0.70]
            if top.size and bottom.size:
                difference = (np.ptp(top) - np.ptp(bottom)) / glyph.shape[1]
                if difference > 0.18:
                    shapes[index] = "7"
                elif difference < -0.24:
                    shapes[index] = "2"
        if set(shapes) != {0, 4, 5, 6}:
            continue
        for value, count in candidates.items():
            text = format(value, "f")
            if count >= 2 and len(text) == 7 and text[3] == "." and all(
                text[index] == digit for index, digit in shapes.items()
            ):
                shape_votes[value] += 1
    return [value for value, count in shape_votes.items() if count >= 2], candidates


def leading_reading(ranked, minimum):
    if ranked and ranked[0][1] >= minimum and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]):
        return ranked[0][0]
    return None


def read_area(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    lines = list(read_text(image, ["zh-Hant", "en-US"]))
    fields = field_crops(lines) or recover_area_fields(image, lines)
    if not fields and (table := recover_degraded_area_table(image, lines)):
        x, arcade_y, other_y = table
        if arcade_has_slash(image, x + 0.043, x + 0.168, arcade_y):
            value, ranked = read_two_decimal_cell(image, x, other_y)
            evidence = "騎樓: 0 (slash); 其他 (tight crops): " + " / ".join(
                f"{number} ({votes})" for number, votes in ranked
            )
            if value is not None:
                return [Decimal(0), value], True, evidence
            return [Decimal(0)], False, evidence
    components, alternatives = [], []
    for label, *region in fields:
        ranked = read_field(image, *region).most_common()
        value = leading_reading(ranked, 3 if len(ranked) > 1 else 2)
        if not ranked and label == "騎樓" and arcade_has_slash(image, *region):
            value = Decimal(0)
            alternatives.append("騎樓: 0 (slash)")
        elif value is None and label in {"騎樓", "其他"}:
            retry = read_sealed_row(image, *region).most_common()
            value = leading_reading(retry, 3)
            if retry:
                alternatives.append(f"{label} (sealed row): " + " / ".join(f"{item} ({votes})" for item, votes in retry))
            if value is None and label == "其他":
                retry = read_rotated_row(image, *region).most_common()
                value = leading_reading(retry, 4)
                if retry:
                    alternatives.append(f"{label} (rotated row): " + " / ".join(f"{item} ({votes})" for item, votes in retry))
                if value is None and not retry:
                    retry = read_tight_other_row(image, *region).most_common()
                    value = leading_reading(retry, 3)
                    if retry:
                        alternatives.append(f"{label} (tight row): " + " / ".join(f"{item} ({votes})" for item, votes in retry))
        elif value is None and label == "基地面積":
            retry = read_slanted_field(image, *region).most_common()
            value = leading_reading(retry, 4)
            if retry:
                alternatives.append(f"{label} (rotated): " + " / ".join(f"{item} ({votes})" for item, votes in retry))
            if value is None:
                revised = read_slanted_field(image, *region, tight=True).most_common()
                value = leading_reading(revised, 6)
                if revised:
                    alternatives.append(f"{label} (trimmed): " + " / ".join(f"{item} ({votes})" for item, votes in revised))
            if value is None:
                decimals = read_four_decimal_field(image, *region).most_common()
                value = leading_reading(decimals, 4)
                if decimals:
                    alternatives.append(f"{label} (four decimals): " + " / ".join(f"{item} ({votes})" for item, votes in decimals))
            if value is None:
                checked, candidates = read_hooked_digits(image, *region)
                if candidates:
                    alternatives.append(f"{label} (stroke check): " + " / ".join(
                        f"{item} ({votes})" for item, votes in candidates.most_common()
                    ))
                if len(checked) == 1:
                    value = checked[0]
        if value is not None:
            components.append(value)
        if ranked:
            alternatives.append(f"{label}: " + " / ".join(f"{value} ({votes})" for value, votes in ranked))
    return components, bool(fields) and len(components) == len(fields), "; ".join(alternatives)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def read_zoning(path):
    parcels = {}
    zones = defaultdict(dict)
    for row in read_parcel_zoning(path):
        key = tuple(row[k] for k in ("行政區", "地段", "normalized_lot"))
        if row["row_type"] == "zone":
            label = row["zone_name"] or row["zone"] or row["zone_code"]
            zones[key][label] = None
        elif row["row_type"] == "parcel_total":
            parcels[key] = row
    return parcels, zones


def permit_floors(paths, *, show_progress):
    best = None
    for path in paths:
        if show_progress:
            print(f"OCR reading the floor count in {path}", file=sys.stderr, flush=True)
        try:
            reading = read_floor_count(path)
        except (OSError, RuntimeError) as error:
            if show_progress:
                print(f"Floor OCR failed for {path}: {error}", file=sys.stderr, flush=True)
            continue
        if reading is not None and (
            best is None or reading.above is not None or reading.basement is not None
        ):
            best = reading
        if best is not None and best.above is not None:
            break
    if best is None:
        return {"floor_ocr_status": "needs_review"}
    return {
        "above_ground_floors": best.above,
        "basement_floors": best.basement,
        "floor_ocr_status": best.status,
        "floor_ocr_text": best.text,
        "floor_ocr_scan": str(best.scan),
    }


def report_parcel_key(district, section, lot):
    parts = re.fullmatch(r"(.+?段)(.*小段)?", section)
    if not parts:
        raise ValueError(f"Unrecognized cadastral section: {section}")
    return district, parts[1], parts[2] or "-", lot


def add_renewal_designations(rows):
    keys = [report_parcel_key(row["district"], row["section"], row["parcel_number"]) for row in rows]
    print("Checking parcel overlap with Taipei’s 115 renewal layer", flush=True)
    matches = parcel_designations(dict.fromkeys(keys))
    for row, key in zip(rows, keys):
        designation, overlap, note = matches[key]
        row.update(renewal_115_designation=designation, renewal_115_overlap=overlap,
                   renewal_115_note=note)


def report(zoning_path, scans_root, reference_path, *, show_progress=False, parcel_input=None,
           read_floors=False, check_land_use=False):
    parcels, zones = read_zoning(zoning_path)
    if parcel_input is not None:
        input_parcels = {}
        for district, section, subsection, lot in read_list(parcel_input):
            full_section = section + ("" if subsection == "-" else subsection)
            key = (district, full_section, lot)
            if key in parcels:
                input_parcels[key] = parcels[key]
                continue
            row = {"section_code": "", "m2": "", "ping": ""}
            try:
                code = section_code(district, section, subsection)
                row["section_code"] = code
                row["nlsc_registered_area_m2"] = format(registered_area(code, lot), "f")
            except (OSError, ValueError) as error:
                print(f"{district} {full_section} {lot}: NLSC area unavailable ({error}).", file=sys.stderr)
            input_parcels[key] = row
        parcels = input_parcels
    verified = {
        row["use_permit_id"]: [Decimal(value) for value in row["components_m2"].split("+")]
        for row in read_csv(reference_path)
    } if reference_path else {}
    scans = defaultdict(list)
    for path in scans_root.glob("*/use/*"):
        match = PERMIT_NAME.fullmatch(path.stem)
        if match and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".tif", ".tiff"} and path.is_file():
            scans[match["permit"]].append(path)

    readings = {}
    if show_progress:
        print(f"Site area OCR found scans for {len(scans)} unique use permit(s).", file=sys.stderr, flush=True)
    for index, (permit, paths) in enumerate(sorted(scans.items()), 1):
        # Page 1 generally holds the site-area field. Try later pages if it yields no reading.
        chosen = sorted(paths, key=lambda path: (path.stem != f"{permit}-page-1", path.name, str(path)))[0]
        components, candidates, complete = [], [], False
        for path in sorted(set(paths), key=lambda path: (path != chosen, path.name, str(path))):
            if path != chosen and path.name == chosen.name:
                continue
            if show_progress:
                print(f"OCR [{index}/{len(scans)}] reading the site area in {path}", file=sys.stderr, flush=True)
            try:
                components, complete, evidence = read_area(path)
            except (OSError, RuntimeError) as error:
                evidence = str(error)
                if show_progress:
                    print(f"OCR failed for {path}: {error}", file=sys.stderr, flush=True)
            if evidence:
                candidates.append(evidence)
            if complete or permit in verified:
                chosen = path
                break
        floor_data = {}
        if read_floors:
            # Permit copies under multiple parcels share the same page name.
            pages = {}
            for path in sorted(paths, key=lambda path: (path.stem != f"{permit}-page-1", path.name, str(path))):
                pages.setdefault(path.name, path)
            floor_data = permit_floors(pages.values(), show_progress=show_progress)
        area_source = "ocr" if complete else "needs_review"
        if permit in verified:
            if components == verified[permit]:
                area_source = "ocr_verified" if complete else "ocr_partial_verified"
            else:
                area_source = "reference"
            components = verified[permit]
        elif not complete:
            components = []
        if show_progress:
            outcome = f"{sum(components)} m² ({area_source})" if components else "site area needs review"
            print(f"{permit}: {outcome}.", file=sys.stderr, flush=True)
        readings[permit] = {
            "use_permit_id": permit,
            "use_permit_area_components_m2": "+".join(map(str, components)),
            "use_permit_land_area_m2": str(sum(components)) if components else "",
            "use_permit_land_area_ping": f"{sum(components) * SQUARE_METERS_TO_PING:.4f}" if components else "",
            "area_source": area_source,
            "ocr_candidates_m2": " | ".join(candidates),
            "scan": str(chosen),
            **floor_data,
        }

    def parcel_number_order(key):
        main, _, sub = key[2].partition("-")
        return int(main), int(sub or 0)

    for key in sorted(parcels, key=parcel_number_order):
        row = parcels[key]
        district, section, lot = key
        parcel_key = report_parcel_key(district, section, lot)
        permit_folder = scans_root / parcel_directory(parcel_key)
        directory = permit_folder / "use"
        permits = sorted(permit for permit, paths in scans.items() if any(path.parent == directory for path in paths))
        designation = (row.get("official_zone_description") or "").strip().rstrip("。")
        registered = row.get("nlsc_registered_area_m2")
        has_mapped_area = row.get("area_basis", "arcgis_mapped") == "arcgis_mapped" and bool(row["m2"])
        cadastral_m2 = registered or row["m2"]
        cadastral_ping = (f"{Decimal(registered) * SQUARE_METERS_TO_PING:.4f}"
                          if registered else row["ping"])
        parcel_data = {
            "district": district, "section": section, "parcel_number": lot, "section_code": row["section_code"],
            "zone": designation or " | ".join(zones[key]),
            "cadastral_land_area_m2": cadastral_m2, "cadastral_land_area_ping": cadastral_ping,
            "cadastral_area_source": ("nlsc_registered" if registered else
                                      "arcgis_mapped_fallback" if has_mapped_area else ""),
            "mapped_land_area_m2": row["m2"] if has_mapped_area else "",
            "mapped_land_area_ping": row["ping"] if has_mapped_area else "",
        }
        if check_land_use and not permits:
            parcel_data["building_status"] = "needs_review"
            if not any(path.is_file() for path in (permit_folder / "construction").glob("*-page-*")):
                try:
                    parcel_data.update(surveyed_building_status(parcel_key))
                except (OSError, ValueError, KeyError) as error:
                    if show_progress:
                        print(f"{district} {section} {lot}: NLSC land use unavailable ({error}).", file=sys.stderr)
                else:
                    if show_progress:
                        print(f"{district} {section} {lot}: {parcel_data['nlsc_land_use']} "
                              f"({parcel_data['building_status']}).", file=sys.stderr)
        for permit in permits or [""]:
            yield {**parcel_data, **readings.get(permit, {
                "area_source": "missing_use_permit", "floor_ocr_status": "missing_use_permit",
            })}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zoning", required=True, type=Path, help="Per-parcel zoning results CSV")
    parser.add_argument("--input", type=Path, help="Original parcel CSV that defines which parcels to include")
    parser.add_argument("--scans", required=True, type=Path, help="Root of the parcel permit folders")
    parser.add_argument("--reference", type=Path, help="CSV of independently transcribed permit area components")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        rows = list(report(args.zoning, args.scans, args.reference, show_progress=True,
                           parcel_input=args.input, read_floors=True, check_land_use=True))
        add_renewal_designations(rows)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    except (ArithmeticError, OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Saved {len(rows)} rows to {args.out}")


if __name__ == "__main__":
    main()
