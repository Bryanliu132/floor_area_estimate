"""Read permit numbers from Taipei map screenshots using Apple Vision on macOS."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from permit_vision import recognize_image

LEGACY_LABEL = re.compile(r"([0-9]{2,3})\.?營\.*([0-9]{4})?")
CONSTRUCTION_LABEL = re.compile(r"([0-9]{2,3})\.{1,2}([^\W\d_]+)\.([^\W\d_]+)\.([0-9]{4})")
CONSTRUCTION_PREFIX = re.compile(r"([0-9]{2,3})\.{1,2}([^\W\d_]+)\.?")
CONSTRUCTION_SUFFIX = re.compile(r"([^\W\d_]+)\.([0-9]{4})")
SERIAL = re.compile(r"[0-9]{4}")


def compact(text):
    normalized = unicodedata.normalize("NFKC", text).replace("营", "營")
    return "".join(normalized.split()).replace("。", ".")


def nearest_below(label, lines, pattern):
    nearby = []
    for line, text in lines:
        if not pattern.fullmatch(text):
            continue
        dx = abs(line["x"] - label["x"])
        dy = label["y"] - line["y"]
        height = max(label["height"], line["height"])
        if dx <= 4 * height and 0 < dy <= 6 * height:
            nearby.append((dx * dx + dy * dy, line, text))
    return min(nearby, key=lambda entry: entry[0])[1:] if nearby else (None, None)


def permit_candidates(lines):
    # Vision can read a dot separator between permit fields as a comma.
    labels = [(line, compact(line["text"]).replace(",", ".")) for line in lines]
    for line, text in labels:
        construction = CONSTRUCTION_LABEL.fullmatch(text)
        if construction:
            year, district, category, serial = construction.groups()
            yield f"{int(year):03}..{district}.{category}.{serial}"
            continue
        legacy = LEGACY_LABEL.fullmatch(text)
        if legacy:
            year, serial = legacy.groups()
            serial = serial or nearest_below(line, labels, SERIAL)[1]
            if serial:
                yield f"{int(year):03}.營...{serial}"
            continue
        prefix = CONSTRUCTION_PREFIX.fullmatch(text)
        if prefix:
            _, suffix = nearest_below(line, labels, CONSTRUCTION_SUFFIX)
            if suffix:
                year, district = prefix.groups()
                yield f"{int(year):03}..{district}.{suffix}"


def read_image_permits(image, *, show_text=False, cache=None):
    passes = recognize_image(image, show_text=show_text, cache=cache)
    return sorted({permit for lines in passes for permit in permit_candidates(lines)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Screenshot cropped around the map label")
    parser.add_argument("--show-text", action="store_true", help="Print raw OCR observations to stderr")
    args = parser.parse_args()
    try:
        candidates = read_image_permits(args.image, show_text=args.show_text)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"OCR failed: {error}\n")
    if not candidates:
        parser.exit(1, "No complete permit number found. Try a tighter crop of the label.\n")
    for permit in candidates:
        print(permit)


if __name__ == "__main__":
    main()
