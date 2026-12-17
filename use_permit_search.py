"""Read use-permit numbers from construction scans and retrieve their official records."""
import argparse
from collections import defaultdict
from pathlib import Path
import re
from subprocess import CalledProcessError
import sys
from tempfile import TemporaryDirectory
import unicodedata

from official_permit_records import search_records
from permit_vision import recognize_image

USE_PERMIT = re.compile(r"(?<![0-9])([0-9]{2,3})(?:年)?(?:使字|使用執照(?:字)?)(?:第)?([0-9]{1,4})(?:號|$)")
USE_PREFIX = re.compile(r"[0-9]{2,3}(?:年)?(?:使字|使用執照(?:字)?)(?:第)?$")
STAMP_SLANTED_ONE = re.compile(r"([0-9]{2,3}使字第[0-9]{3})/(號?)")
NUMBER = re.compile(r"[0-9]{1,4}號?")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def use_permit_ids(passes):
    matches = set()
    for lines in passes:
        observations = [(line, "".join(unicodedata.normalize("NFKC", line["text"]).split())) for line in lines]
        for line, text in observations:
            # A handwritten final 1 can look like a slash inside this digit field.
            text = STAMP_SLANTED_ONE.sub(r"\g<1>1\2", text) if STAMP_SLANTED_ONE.fullmatch(text) else text
            match = USE_PERMIT.search(text)
            if not match:
                if not USE_PREFIX.search(text):
                    continue
                nearby = [
                    (other["x"] - line["x"], number)
                    for other, number in observations
                    if NUMBER.fullmatch(number)
                    and 0 < other["x"] - line["x"] <= 0.4
                    and abs(other["y"] - line["y"]) <= max(line["height"], other["height"]) * 0.5
                ]
                if nearby:
                    match = USE_PERMIT.search(text + min(nearby)[1])
            if match:
                year, serial = match.groups()
                matches.add(f"{int(year):03}.使...{int(serial):04}")
    return sorted(matches)


def recover_fragmented_stamp(passes):
    lines = passes[0]
    readings = set()
    for line in lines:
        text = "".join(line["text"].split())
        if stamp := re.fullmatch(r"使字第([0-9]{3,4})號", text):
            years = {
                year.replace("/", "1")
                for other in lines
                if re.fullmatch(r"[0-9][0-9/]", year := other["text"].strip())
                and 0 < line["x"] - other["x"] <= line["width"]
                and abs(line["y"] - other["y"]) < line["height"] / 2
            }
            if len(years) == 1:
                readings.add(f"{int(years.pop()):03}.使...{int(stamp[1]):04}")
        if stamp := re.fullmatch(r"([0-9]{2,3})使字第([0-9/]{4})號?", text):
            serial = stamp[2].replace("/", "1")
            if "/" in stamp[2] and any(
                re.fullmatch(r"使字第" + serial + r"號?", "".join(other["text"].split()))
                for crop in passes[1:] for other in crop
            ):
                readings.add(f"{int(stamp[1]):03}.使...{serial}")
    return sorted(readings)


def scan_paths(source):
    if source.is_file():
        if source.suffix.lower() in IMAGE_EXTENSIONS:
            return [source]
        raise ValueError("Expected a JPG, PNG, or TIFF construction permit scan.")
    if source.is_dir():
        return sorted(path for path in source.rglob("*-page-*")
                      if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
                      and "use" not in path.relative_to(source).parts[:-1]
                      and not re.match(r"[0-9]{3}\.使\.", path.name))
    raise ValueError(f"Scan path does not exist: {source}")


def use_destination(image, output):
    if image.parent.name == "construction":
        identity = image.parent.parent
        return (output / identity.name if output else identity) / "use"

    # Older downloads either used a parcel folder directly or a flat output folder.
    permit = re.sub(r"-page-[0-9]+$", "", image.stem)
    parent = image.parent
    if parent.name == permit or re.fullmatch(r".+-.+段-(?:.+小段-)?[0-9]+(?:-[0-9]+)?", parent.name):
        return (output / parent.name if output else parent) / "use"
    return (output or parent) / permit / "use"


def plausible_recovered_ids(image, matches):
    """Treat an earlier year on a reconstructed stamp as unresolved."""
    construction = re.match(r"^([0-9]{3})\..*-page-[0-9]+$", image.stem)
    if not construction:
        return matches
    return [permit for permit in matches if int(permit[:3]) >= int(construction[1])]


def read_use_permit_ids(image, *, cache=None):
    if cache is None:
        with TemporaryDirectory(prefix="taipei-use-permit-ocr-") as directory:
            return read_use_permit_ids(image, cache=directory)
    passes = recognize_image(image, document=True, cache=cache)
    matches = use_permit_ids(passes)
    if matches and passes:
        try:
            from use_permit_stamp_ocr import verify_split_stamp_serial
        except ImportError:
            pass
        else:
            matches = verify_split_stamp_serial(image, passes[0], matches)
    if not matches:
        candidates = use_permit_ids(recognize_image(image, handwritten=True, cache=cache))
        matches = plausible_recovered_ids(image, candidates)
    if not matches and passes and any("使字" in line["text"] and line["y"] > 0.85 for line in passes[0]):
        candidates = use_permit_ids(recognize_image(image, stamp_header=True, cache=cache))
        matches = plausible_recovered_ids(image, candidates)
    if not matches and passes:
        matches = recover_fragmented_stamp(passes)
        if not matches:
            try:
                from use_permit_stamp_ocr import recover_form_stamp
            except ImportError:
                pass
            else:
                matches = recover_form_stamp(image, passes[0])
    if not matches and passes and any("使字" in line["text"] for line in passes[0]):
        try:
            from use_permit_stamp_ocr import recover_stamp_year
        except ImportError:
            print("For faded stamp OCR, install requirements-ocr.txt.", file=sys.stderr)
        else:
            matches = recover_stamp_year(image, passes[0])
    if not matches:
        try:
            from use_permit_stamp_ocr import recover_top_stamp_serial
        except ImportError:
            pass
        else:
            matches = recover_top_stamp_serial(image)
    return matches


def retrieve_use_permits(images, *, output=None, ocr_only=False, require_each=False, captcha_in_terminal=False):
    destinations = defaultdict(set)
    documents = defaultdict(list)
    for image in images:
        stem, _, page = image.stem.rpartition("-page-")
        document = image.parent / (stem if page.isdecimal() else image.stem)
        documents[document].append((int(page) if page.isdecimal() else 0, image))
    failures = False
    print(f"\nUse permit lookup from {len(images)} construction scan(s)", flush=True)
    with TemporaryDirectory(prefix="taipei-use-permit-ocr-") as cache:
        for index, pages in enumerate(documents.values(), 1):
            needs_review = False
            for _, image in sorted(pages):
                print(f"OCR [document {index}/{len(documents)}] reading the use permit number in {image}", flush=True)
                try:
                    matches = read_use_permit_ids(image, cache=cache)
                except (OSError, ValueError, CalledProcessError, RuntimeError) as error:
                    print(f"{image}: OCR failed ({error})", file=sys.stderr)
                    needs_review = True
                    continue
                if len(matches) != 1:
                    detail = ("conflicting use-permit candidates: " + ", ".join(matches)
                              if matches else "no complete use-permit number")
                    print(f"{image}: {detail}.", file=sys.stderr)
                    if matches:
                        needs_review = True
                    continue
                permit = matches[0]
                print(f"{image}: {permit}", flush=True)
                destinations[permit].add(use_destination(image, output))
                break
            else:
                failures |= needs_review

    expected = {use_destination(image, output) for image in images}
    matched = {folder for folders in destinations.values() for folder in folders}
    if require_each:
        for folder in sorted(expected - matched):
            print(f"{folder.parent}: No use-permit number recovered from its construction scans.", file=sys.stderr)
            failures = True
    if not destinations:
        return False
    if ocr_only:
        return not failures
    return download_use_permits(destinations, captcha_in_terminal=captcha_in_terminal) and not failures


def download_use_permits(destinations, *, captcha_in_terminal=False):
    print(f"\nUse permit retrieval for {len(destinations)} unique permit(s)", flush=True)
    jobs = []
    for permit, folders in sorted(destinations.items()):
        year, _, _, _, serial = permit.split(".")
        jobs.append((permit, (year, "使", "", "", serial), sorted(folders)))
    return search_records(jobs, captcha_in_terminal=captcha_in_terminal)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scans", required=True, type=Path, help="Construction permit image or folder of downloaded scans")
    parser.add_argument("--permit", help="Use a verified ID such as 055.使...0228 for a single parcel instead of OCR")
    parser.add_argument("--captcha-in-terminal", action="store_true", help="Enter the CAPTCHA manually in the terminal without opening a Chrome window")
    parser.add_argument("--out", type=Path, help="Parent folder for use-permit results")
    parser.add_argument("--ocr-only", action="store_true", help="Print detected use-permit numbers without opening Chrome")
    args = parser.parse_args()
    try:
        images = scan_paths(args.scans)
        if not images:
            raise ValueError("No construction permit scan images found.")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")

    if args.permit:
        folders = {use_destination(image, args.out) for image in images}
        if len(folders) != 1:
            parser.error("--permit requires scans for a single parcel.")
        folder = folders.pop()
        if not re.fullmatch(r"[0-9]{3}\.使\.{3}[0-9]{4}", args.permit):
            parser.error("Expected a use permit ID such as 055.使...0228.")
    try:
        if args.permit:
            print(f"{folder.parent}: Using supplied use permit {args.permit}", flush=True)
            retrieved = args.ocr_only or download_use_permits({args.permit: {folder}}, captcha_in_terminal=args.captcha_in_terminal)
        else:
            retrieved = retrieve_use_permits(
                images, output=args.out, ocr_only=args.ocr_only,
                captcha_in_terminal=args.captcha_in_terminal,
            )
    except (ImportError, EOFError, KeyboardInterrupt, RuntimeError) as error:
        parser.exit(1, f"Official permit search stopped. {error}\n")
    return int(not retrieved)


if __name__ == "__main__":
    raise SystemExit(main())
