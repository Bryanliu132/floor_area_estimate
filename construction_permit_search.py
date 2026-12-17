"""Find Taipei permit scans from parcels, map screenshots, or permit numbers."""
import argparse
from collections import defaultdict
import csv
from http.cookiejar import CookieJar
from pathlib import Path
import re
from subprocess import CalledProcessError
import sys
from urllib.request import HTTPCookieProcessor, build_opener

from construction_permit_download import download_permit, parcel_permits
from construction_permit_ocr import read_image_permits
from official_permit_records import search_records
from parcel_building_status import LIKELY_NO_BUILDING, surveyed_building_status
from permit_storage import permit_destinations
from taipei_zoning_batch import read_list
from use_permit_search import IMAGE_EXTENSIONS, retrieve_use_permits

PERMIT_PATTERN = re.compile(r"([0-9]{3})\.([建營]?)\.([^./\\]*)\.([^./\\]*)\.([0-9]{4})")
def read_permits(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = csv.DictReader(file)
        for column in ("permit_number", "執照號碼"):
            if column in (rows.fieldnames or []):
                return [row[column] for row in rows if row[column] and row[column].strip()]
    raise ValueError("Expected a CSV column named permit_number or 執照號碼.")


def normalize_permit(value):
    permit = value.strip().replace(".Daan.Xin.", ".大安.新.")
    match = PERMIT_PATTERN.fullmatch(permit)
    if not match or any(part and not part.isalnum() for part in match.groups()[2:4]):
        raise ValueError(f"Expected a complete permit number such as 055..大安.新.0019, got {value!r}.")
    return permit, match.groups()


def permits_from_parcels(keys):
    permits = defaultdict(set)
    failures = False
    for index, key in enumerate(keys, 1):
        parcel_label = " ".join(key)
        print(f"Construction permit lookup [{index}/{len(keys)}] {parcel_label}", flush=True)
        try:
            matches = parcel_permits(key)
            if not matches:
                try:
                    land_use = surveyed_building_status(key, no_mapped_permit=True)
                except (OSError, ValueError, KeyError) as error:
                    print(f"{parcel_label}: NLSC land use unavailable ({error}).", file=sys.stderr)
                else:
                    if land_use["building_status"] == LIKELY_NO_BUILDING:
                        print(f"{parcel_label}: Likely no building based on NLSC land use.", flush=True)
                        continue
                raise ValueError("No complete UDD permit label was found inside the parcel or a qualifying shared building site.")
            print(f"{parcel_label}: {', '.join(sorted(matches))}", flush=True)
            for permit in matches:
                permits[permit].add(key)
        except (OSError, ValueError, KeyError) as error:
            print(f"{parcel_label}: {error}", file=sys.stderr)
            failures = True
    return permits, failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--permit", help="Map permit ID, for example 055..大安.新.0019")
    source.add_argument("--image", type=Path, help="Map screenshot cropped around one permit label")
    source.add_argument("--parcel", nargs=4, metavar=("DISTRICT", "SECTION", "SUBSECTION", "LOT"),
                        help="Parcel for UDD boundary lookup; use - for an absent subsection")
    source.add_argument("--parcels", type=Path, help="Parcel CSV with 行政區,地段,地號 columns")
    source.add_argument("--csv", type=Path, help="UTF-8 CSV with a permit_number or 執照號碼 column")
    parser.add_argument("--with-use", action="store_true",
                        help="Read construction scans and retrieve the associated use permits")
    parser.add_argument("--captcha-in-terminal", action="store_true", help="Enter the CAPTCHA manually in the terminal without opening a Chrome window")
    parser.add_argument("--out", type=Path, default=Path("results/official_permits"))
    args = parser.parse_args()
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    failures = False
    parcel_matches = {}
    try:
        if args.parcel or args.parcels:
            keys = read_list(args.parcels) if args.parcels else [tuple(args.parcel)]
            parcel_matches, failures = permits_from_parcels(keys)
            raw = sorted(parcel_matches)
        elif args.image:
            print(f"OCR reading the construction permit number in {args.image}.", flush=True)
            raw = read_image_permits(args.image)
            if not raw:
                raise ValueError("OCR found no complete permit number. Zoom into the map until the label appears, then capture both lines.")
            if len(raw) != 1:
                raise ValueError(f"OCR found multiple candidates: {', '.join(raw)}. Crop to one label or use --permit.")
            print(f"OCR recognized {raw[0]}", flush=True)
        else:
            raw = read_permits(args.csv) if args.csv else [args.permit]
        permits = dict(normalize_permit(value) for value in raw)
        if not permits:
            if (args.parcel or args.parcels) and not failures:
                return 0
            raise ValueError("No permit numbers found.")
    except (OSError, ValueError, CalledProcessError, ImportError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")
    pending = {}
    print(f"\nConstruction permit retrieval for {len(permits)} unique permit(s)", flush=True)
    for index, (permit, fields) in enumerate(permits.items(), 1):
        print(f"Construction permit [{index}/{len(permits)}] {permit}", flush=True)
        try:
            download_permit(opener, permit, args.out, parcels=parcel_matches.get(permit, ()))
        except (OSError, ValueError, KeyError) as error:
            print(f"{permit}: Direct viewer failed ({error}). Trying official records search.", file=sys.stderr)
            pending[permit] = fields
    jobs = [(permit, fields, permit_destinations(args.out, permit, parcel_matches.get(permit, ())))
            for permit, fields in pending.items()]
    try:
        if jobs:
            print(f"Searching official records for {len(jobs)} construction permit(s).", flush=True)
        if jobs and not search_records(jobs, captcha_in_terminal=args.captcha_in_terminal):
            failures = True
        if args.with_use:
            scans = set()
            for permit in permits:
                destinations = permit_destinations(args.out, permit, parcel_matches.get(permit, ()))
                for folder in destinations:
                    scans.update(path for path in folder.glob(f"{permit}-page-*")
                                 if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS)
            if scans:
                if not retrieve_use_permits(
                    sorted(scans), require_each=True,
                    captcha_in_terminal=args.captcha_in_terminal,
                ):
                    failures = True
            else:
                print("No construction scan images are available for use-permit OCR.", file=sys.stderr)
                failures = True
    except (ImportError, EOFError, KeyboardInterrupt, RuntimeError) as error:
        parser.exit(1, f"Permit search stopped. {error}\n")
    return int(failures)


if __name__ == "__main__":
    raise SystemExit(main())
