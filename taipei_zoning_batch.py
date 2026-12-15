"""Calculate zoning areas for a Taipei parcel CSV (行政區, 地段, 地號).
Install: python -m pip install "shapely>=2.1" pyproj
Usage: python taipei_zoning_batch.py input.csv --out results
Writes parcel_zoning.csv and zone_totals.csv after all lookups succeed.
"""
import csv
import math
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path
import argparse
import json
import re
from collections import defaultdict
from urllib.parse import urlencode
from urllib.request import urlopen

from pyproj import Transformer

from nlsc_cadastral import registered_area, section_code
from taipei_parcel_zoning import ZONING_SOURCE_ROW, description_kind, parcel_descriptions

ROOT = "https://uptilev.gov.taipei/arcgis/rest/services/"
LAND = ROOT + "Urban/Land/MapServer/"
ZONES = ROOT + "UrbanPlan2/UP2/MapServer/2"
PROJECT = Transformer.from_crs(4326, 3826, always_xy=True).transform


class ParcelBoundaryNotFound(ValueError):
    """The city parcel layer returned no matching feature."""


def query(layer, **params):
    url = layer + "/query?" + urlencode({"f": "json", **params})
    with urlopen(url, timeout=60) as response:
        data = json.load(response)
    if "error" in data:
        raise ValueError(f"City API returned {data['error']}")
    if data.get("exceededTransferLimit"):
        raise ValueError("City API truncated the response. Cannot compute complete areas.")
    return data["features"]


def literal(value):
    return "'" + value.replace("'", "''") + "'"


@lru_cache(maxsize=256)
def arcgis_section_code(district, section, subsection):
    part = "(SECT2 IS NULL OR SECT2 = '')" if subsection == "-" else "SECT2 = " + literal(subsection)
    sections = query(LAND + "0", where=f"TOWN = {literal(district)} AND SECT1 = {literal(section)} AND {part}",
                     outFields="SECTCODE", returnGeometry="false")
    codes = {f["attributes"]["SECTCODE"] for f in sections}
    if len(codes) != 1:
        raise ValueError(f"Expected one section code, found {len(codes)}. Check Chinese names.")
    return codes.pop()


def get_parcel(district, section, subsection, lot):
    from shapely.geometry import shape

    code = arcgis_section_code(district, section, subsection)
    match = re.fullmatch(r"([0-9]{1,4})(?:-([0-9]{1,4}))?", lot)
    if not match:
        raise ValueError("Use a parcel number such as 123 or 123-4.")
    main, sub = int(match[1]), int(match[2] or 0)
    variants = {f"{main:04}{sub:04}", f"{main:04}-{sub:04}", f"{main}-{sub}"}
    variants.add(f"{main}-{sub}" if sub else str(main))
    values = ", ".join(literal(v) for v in sorted(variants))
    lots = query(LAND + "1", where=f"SECTCODE = {literal(code)} AND LANDCODE IN ({values})",
                 f="geojson", outSR=4326, outFields="LANDCODE")
    if not lots:
        raise ParcelBoundaryNotFound(f"Taipei ArcGIS has no boundary for {code} lot {lot}.")
    if len(lots) != 1:
        raise ValueError(f"Expected one parcel for {code} lot {lot}, found {len(lots)}.")
    geom = shape(lots[0]["geometry"])
    if geom.geom_type not in {"Polygon", "MultiPolygon"} or geom.is_empty:
        raise ValueError("Missing parcel boundary.")
    return code, geom


def metrics(area, total):
    return {"m2": area, "ft2": area / 0.09290304,
            "ping": area * 0.3025, "percent": 100 * area / total if total else 0}


def breakdown(parcel, features):
    from shapely import make_valid, transform
    from shapely.geometry import GeometryCollection, shape
    from shapely.ops import unary_union

    boundary = make_valid(transform(parcel, PROJECT, interleaved=False))
    total = boundary.area
    if total <= 0:
        raise ValueError("Parcel has zero mapped area.")
    pieces = defaultdict(list)
    for feature in features:
        props = feature["properties"]
        key = (props["分區簡稱"] or "", props["使用分區"] or "", props["分區代碼"] or "")
        geom = make_valid(transform(shape(feature["geometry"]), PROJECT, interleaved=False))
        clipped = geom.intersection(boundary)
        if clipped.area > 0:
            pieces[key].append(clipped)

    # Reserve areas claimed by multiple distinct designations for separate reporting.
    groups = {key: unary_union(parts) for key, parts in pieces.items()}
    covered = ambiguous = GeometryCollection()
    for geom in groups.values():
        ambiguous = ambiguous.union(covered.intersection(geom))
        covered = covered.union(geom)
    rows = []
    for (label, name, code), geom in groups.items():
        area = geom.difference(ambiguous).area
        if area > 0:
            rows.append({"zone": label, "name": name, "code": code, **metrics(area, total)})
    return {"mapped_parcel": metrics(total, total),
            "zones": sorted(rows, key=lambda row: -row["m2"]),
            "overlapping_designations": metrics(ambiguous.area, total),
            "unmapped": metrics(boundary.difference(covered).area, total)}


def read_list(path):
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp950")
    reader = csv.DictReader(text.splitlines())
    required = {"行政區", "地段", "地號"}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError("Expected CSV headers 行政區,地段,地號.")
    entries = {}
    for row in reader:
        district, section, original = (unicodedata.normalize("NFKC", row[k] or "").strip()
                                       for k in ("行政區", "地段", "地號"))
        parts = re.fullmatch(r"(.+?段)(.*小段)?", section)
        lot = original.removesuffix("地號").replace("之", "-")
        if re.fullmatch(r"[0-9]{8}", lot):
            lot = lot[:4] + "-" + lot[4:]
        digits = re.fullmatch(r"([0-9]{1,4})(?:-([0-9]{1,4}))?", lot)
        if not district or not parts or not digits:
            raise ValueError(f"Invalid entry at CSV line {reader.line_num}: {row}")
        main, sub = int(digits[1]), int(digits[2] or 0)
        lot = f"{main}-{sub}" if sub else str(main)
        key = (district, parts[1], parts[2] or "-", lot)
        if key in entries:
            print(f"Skipping duplicate on line {reader.line_num}: {key}", file=sys.stderr)
        entries.setdefault(key, original)
    if not entries:
        raise ValueError("The CSV has no parcels.")
    return entries


def formatted(area, total):
    vals = metrics(area, total)
    return [f"{vals[k]:.{p}f}" for k, p in (("m2", 4), ("ft2", 2), ("ping", 4), ("percent", 4))]


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        csv.writer(out).writerows(rows)


def zoning_amounts(result, description):
    amounts = {
        ("zone", row["zone"], row["name"], row["code"]): row["m2"]
        for row in result["zones"]
    }
    overlap = result["overlapping_designations"]["m2"]
    if description and len(amounts) == 1 and overlap == 0:
        zone = next(iter(amounts))
        if description.strip().rstrip("。") == zone[2] and zone[2]:
            return {zone: result["mapped_parcel"]["m2"]}, "confirmed_single_zone"
    if description:
        status = "confirmed_split" if description_kind(description) == "split" else "official_review"
    elif len(amounts) > 1:
        status = "mapped_split"
    elif len(amounts) == 1 and overlap == 0 and result["unmapped"]["m2"] == 0:
        status = "single_mapped_zone"
    else:
        status = "incomplete_overlay"
    for row_type in ("overlapping_designations", "unmapped"):
        amounts[(row_type, "", "", "")] = result[row_type]["m2"]
    return amounts, status


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, default=Path("."))
    parser.add_argument("--arcgis-splits", action="store_true",
                        help="Calculate mapped areas for split parcels and possible boundary splits")
    args = parser.parse_args()
    entries = read_list(args.input)
    official_descriptions = parcel_descriptions(entries)
    columns = ["row_type", "zone", "zone_name", "zone_code", "m2", "ft2", "ping", "percent"]
    details = [ZONING_SOURCE_ROW,
               ["行政區", "地段", "地號", "normalized_lot", "section_code", *columns,
                "zoning_status", "official_zone_description", "nlsc_registered_area_m2", "area_basis"]]
    sums = defaultdict(float)
    summaries = defaultdict(float)
    grand_total = 0.0
    for key, original in entries.items():
        district, section, sub, lot = key
        print(" ".join(key), file=sys.stderr, flush=True)
        description = official_descriptions.get(key, "")
        kind = description_kind(description)
        code, recorded_area = "", ""
        try:
            code = section_code(district, section, sub)
            recorded_area = format(registered_area(code, lot), "f")
        except (OSError, ValueError) as error:
            print(f"{' '.join(key)}: NLSC area unavailable ({error}).",
                  file=sys.stderr, flush=True)
        prefix = [district, section + ("" if sub == "-" else sub), original, lot, code]
        status = {"single": "confirmed_single_zone", "split": "confirmed_split", "review": "official_review"}[kind]
        if not description:
            status = "official_zoning_unavailable"
        possible_split = kind == "split" or "是否在" in description
        parcel = None
        if args.arcgis_splits and possible_split:
            print(f"{lot}: Checking split geometry in ArcGIS.", file=sys.stderr, flush=True)
            try:
                _, parcel = get_parcel(*key)
            except (OSError, ValueError) as error:
                print(f"{lot}: ArcGIS split boundary unavailable ({error}).", file=sys.stderr, flush=True)
        if parcel is None:
            area = float(recorded_area) if recorded_area else 0
            values = formatted(area, area) if recorded_area else [""] * 4
            metadata = [status, description, recorded_area, "nlsc_registered" if recorded_area else ""]
            if kind == "single":
                name = description.strip().rstrip("。")
                label = ("zone", name, name, "")
                details.append([*prefix, *label, *values, *metadata])
                if recorded_area:
                    summaries[label] += area
            details.append([*prefix, "parcel_total", "", "", "", *values, *metadata])
            continue
        zones = query(ZONES, geometry=",".join(map(str, parcel.bounds)), geometryType="esriGeometryEnvelope",
                      inSR=4326, spatialRel="esriSpatialRelIntersects", outSR=4326, f="geojson",
                      outFields="分區簡稱,使用分區,分區代碼", returnGeometry="true")
        result = breakdown(parcel, zones)
        total = result["mapped_parcel"]["m2"]
        grand_total += total
        amounts, status = zoning_amounts(result, description)
        if not math.isclose(sum(amounts.values()), total, abs_tol=0.001, rel_tol=1e-8):
            raise ValueError(f"Area reconciliation failed for {key}.")
        for label, area in amounts.items():
            sums[label] += area
            details.append([*prefix, *label, *formatted(area, total), status, description, recorded_area, "arcgis_mapped"])
        details.append([*prefix, "parcel_total", "", "", "", *formatted(total, total), status, description,
                        recorded_area, "arcgis_mapped"])
    summary = [[*columns, "area_basis"]]
    for basis, amounts in (("nlsc_registered", summaries), ("arcgis_mapped", sums)):
        if not amounts:
            continue
        total = grand_total if basis == "arcgis_mapped" else sum(amounts.values())
        for label, area in sorted(amounts.items(), key=lambda pair: (pair[0][0] != "zone", -pair[1])):
            summary.append([*label, *formatted(area, total), basis])
        summary.append(["total", "", "", "", *formatted(total, total), basis])
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(args.out / "parcel_zoning.csv", details)
    write_csv(args.out / "zone_totals.csv", summary)


if __name__ == "__main__":
    main()
