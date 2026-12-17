"""Read floor-count cells from Taipei use-permit scans with Apple Vision."""
from dataclasses import dataclass
from pathlib import Path
import re

from PIL import Image, ImageOps

from vision_image_ocr import read_text

LANGUAGES = ["zh-Hant", "en-US"]
DIGITS = dict(zip("零一二三四五六七八九", range(10)))
DIGITS.update(zip("〇壹貳參肆伍陸柒捌玖", range(10)))
DIGITS.update(两=2, 兩=2, 贰=2, 叁=3, 陆=6)
NUMERAL = r"[0-9零〇一二三四五六七八九壹貳參肆伍陸柒捌玖两兩贰叁陆十拾百佰]+"
VALUE = re.compile(rf"(?:(地上|地下))?({NUMERAL})(?:層|楼|樓)?[。.]?")


@dataclass
class FloorReading:
    above: int | None
    basement: int | None
    text: str
    scan: Path
    status: str


def floor_number(text):
    if text.isascii() and text.isdecimal():
        return int(text)
    text = text.translate(str.maketrans("拾佰", "十百"))
    total, digit, last_unit = 0, None, 1000
    for char in text:
        if char in DIGITS:
            if digit not in (None, 0):
                return None
            digit = DIGITS[char]
        else:
            unit = {"十": 10, "百": 100}.get(char)
            if unit is None or unit >= last_unit or digit == 0:
                return None
            total += (1 if digit is None else digit) * unit
            digit, last_unit = None, unit
    return total + (digit or 0)


def parse_floor_text(text, *, allow_bare=False):
    """Return an above-ground and basement count from a floor-count cell."""
    text = re.sub(r"[\s,，、/／]", "", text)
    matches = list(VALUE.finditer(text))
    if not matches or "".join(m[0] for m in matches) != text:
        return None, None
    counts = {}
    for match in matches:
        kind, numeral = match.groups()
        if kind is None and (len(matches) != 1 or not (allow_bare or re.search("[層樓楼]", match[0]))):
            return None, None
        kind = kind or "地上"
        count = floor_number(numeral)
        if count is None or not (int(kind == "地上") <= count <= 200) or kind in counts:
            return None, None
        counts[kind] = count
    return counts.get("地上"), counts.get("地下")


def field_crop(image, left, right, y, half_height, scale=3):
    width, height = image.size
    crop = image.crop((round(left * width), round((1-y-half_height) * height),
                       round(right * width), round((1-y+half_height) * height)))
    if scale == (3, 5):
        crop = ImageOps.autocontrast(crop.getchannel("G")).convert("RGB")
    sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
    enlarged = crop.resize((crop.width * sx, crop.height * sy))
    return ImageOps.expand(enlarged, 30, fill="white")


def floor_fields(image, lines):
    for label, x, y in lines:
        if not 0.45 < y < 0.9:
            continue
        if label in {"層數", "樓層數", "樓層", "層楝戶數", "層棟戶數"}:
            yield x, y, False

    # The small photocopy layout sometimes loses 層數 during full-page OCR.
    # Its count cell is between the structural material and the unit-count field.
    if image.width < 900:
        for token, x, y in lines:
            if 0.21 < x < 0.37 and 0.45 < y < 0.8 and "混凝土" in token:
                yield x + 0.145, y, True


def read_floor_count(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    lines = list(read_text(image, LANGUAGES))
    unresolved = None
    for x, y, photocopy in floor_fields(image, lines):
        if photocopy:
            regions = ((.063, .123, .009, 3, False), (.059, .138, .013, 2, False))
        else:
            regions = ((.044, .168, .012, 3, False), (.060, .152, .010, 3, False),
                       (.070, .133, .010, 3, True), (.076, .126, .014, 3, True),
                       (.090, .127, .009, 3, True), (.060, .130, .011, (3, 5), True))
        # Snap a retry to the same normalized grid across scan resolutions.
        attempts = [(cx, cy, region)
                    for cx, cy in ((x, y), (round(x, 3), round(y, 3)))
                    for region in regions]
        if not photocopy:
            # Stamped numerals can sit below the printed 層數 label's baseline.
            attempts.extend(((x, y, (.040, .170, .016, (3, 5), False)),
                             (x, y - .006, (.040, .170, .016, (3, 5), True))))
        for center_x, center_y, (left, right, half, scale, allow_bare) in attempts:
            if not 0 <= center_x + left < center_x + right <= 1:
                continue
            crop = field_crop(image, center_x + left, center_x + right, center_y, half, scale)
            text = "".join(token for token, *_ in read_text(crop, LANGUAGES))
            above, basement = parse_floor_text(text, allow_bare=allow_bare)
            if above is not None:
                return FloorReading(above, basement, text, path, "ocr")
            if unresolved is None or basement is not None:
                unresolved = FloorReading(above, basement, text, path, "needs_review")
    return unresolved
