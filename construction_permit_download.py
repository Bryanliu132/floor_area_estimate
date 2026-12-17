"""Download Taipei construction permit stubs by permit number or parcel CSV."""
import argparse
from collections import defaultdict
from http.cookiejar import CookieJar
import json
import re
from pathlib import Path
import sys
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from permit_storage import permit_destinations, reuse_permit_pages, save_permit_pages
from construction_permit_ocr import CONSTRUCTION_LABEL, LEGACY_LABEL, compact
from nlsc_cadastral import parcel_location, parcel_numbers, section_code
from taipei_zoning_batch import query, read_list

UDD_MAP_LAYERS = "https://www.historygis.udd.gov.taipei/arcgis/rest/services/Urban/"
MIN_SHARED_SITE_COVERAGE = 0.95
RECORD_VIEWER = "https://bmenew.gov.taipei/e/BudViewer.aspx"
IMAGE_VIEWER = "https://img2.gov.taipei/Handler/ImgHdlr.ashx"


def cadastral_boundary(parcel_key):
    from shapely.geometry import shape
    from shapely.ops import unary_union

    district, section, subsection, lot = parcel_key
    code = section_code(district, section, subsection)
    _, landno = parcel_numbers(code, lot)
    _, bounds = parcel_location(*parcel_key)
    envelope = dict(geometry=",".join(map(str, bounds)), geometryType="esriGeometryEnvelope",
                    inSR=4326, outSR=4326, f="geojson")
    parcels = query(UDD_MAP_LAYERS + "Land/MapServer/5", **envelope, outFields="SECTCODE,LANDCODE")
    lot_formats = {lot, landno, f"{landno[:4]}-{landno[4:]}"}
    boundary = unary_union([
        shape(feature["geometry"]) for feature in parcels
        if feature["properties"]["SECTCODE"] == code and feature["properties"]["LANDCODE"] in lot_formats
        and feature.get("geometry")
    ])
    if boundary.is_empty:
        raise ValueError(f"The UDD map did not return a cadastral boundary for {code} lot {lot}.")
    return boundary


def parcel_permits(parcel_key, *, boundary=None):
    from shapely.geometry import shape

    if boundary is None:
        boundary = cadastral_boundary(parcel_key)
    permits = permits_inside(boundary)
    if permits or not boundary.area:
        return permits

    envelope = dict(geometry=",".join(map(str, boundary.bounds)), geometryType="esriGeometryEnvelope",
                    inSR=4326, outSR=4326, f="geojson")
    sites = query(UDD_MAP_LAYERS + "BldgLicense/MapServer/1", **envelope,
                  where="NAME = '建物基地範圍'", outFields="number")
    candidates = set()
    for feature in sites:
        if not feature.get("geometry"):
            continue
        site = shape(feature["geometry"])
        if boundary.intersection(site).area >= MIN_SHARED_SITE_COVERAGE * boundary.area:
            candidates.update(permits_inside(site))
    if len(candidates) == 1:
        print(f"{' '.join(parcel_key)}: Matched a shared UDD building site.", flush=True)
        return candidates
    if candidates:
        raise ValueError(f"Multiple construction permits on shared UDD sites: {', '.join(sorted(candidates))}.")
    return set()


def permits_inside(boundary):
    from shapely.geometry import shape

    envelope = dict(geometry=",".join(map(str, boundary.bounds)), geometryType="esriGeometryEnvelope",
                    inSR=4326, outSR=4326, f="geojson")
    labels = query(UDD_MAP_LAYERS + "BldgLicense/MapServer/0", **envelope, outFields="NUM,TEXT")
    lines = {
        int(feature["properties"]["NUM"]): compact(feature["properties"]["TEXT"])
        for feature in labels
        if feature.get("geometry") and boundary.contains(shape(feature["geometry"]))
        and str(feature["properties"].get("NUM")).isdigit() and feature["properties"].get("TEXT")
    }
    # The layer stores stacked labels as consecutive numbered text fragments.
    permits = set()
    for start, line in lines.items():
        if not re.match(r"^[0-9]{2,3}\.", line):
            continue
        for index in range(start, start + 4):
            if index not in lines:
                break
            if index != start:
                if re.match(r"^[0-9]{2,3}\.", lines[index]):
                    break
                line += lines[index]
            if match := CONSTRUCTION_LABEL.fullmatch(line.rstrip(".")):
                year, place, category, serial = match.groups()
                permits.add(f"{int(year):03}..{place}.{category}.{serial}")
                break
            if (match := LEGACY_LABEL.fullmatch(line)) and match[2]:
                permits.add(f"{int(match[1]):03}.營...{match[2]}")
                break
    return permits


def viewer_post(opener, url, values, referer, *, form=False):
    body = urlencode(values) if form else json.dumps(values)
    content_type = "application/x-www-form-urlencoded" if form else "application/json; charset=utf-8"
    request = Request(url, data=body.encode(), headers={
        "Content-Type": content_type, "Referer": referer, "X-Requested-With": "XMLHttpRequest",
    })
    with opener.open(request, timeout=30) as response:
        if form:
            return response.geturl()
        data = json.load(response)
    if data.get("ResultCode") != "1":
        raise ValueError(f"Official viewer returned {data.get('ResultCode')}: {data.get('ResultCodeDesc')}")
    return data


def download_permit(opener, permit, output, *, parcels=()):
    if not permit.replace(".", "").isalnum() or not permit.rsplit(".", 1)[-1].isdigit():
        raise ValueError(f"Incomplete or invalid permit number: {permit}")
    destinations = permit_destinations(output, permit, parcels)
    if reuse_permit_pages(permit, destinations):
        return
    print(f"{permit}: Opening the direct construction permit viewer.", flush=True)
    query = urlencode({"id": "PwdEWeb", "ts": "01", "lid": permit})
    with opener.open(f"{RECORD_VIEWER}?{query}", timeout=30) as response:
        viewer_url = response.geturl()
    viewer = urlsplit(viewer_url)
    if viewer.hostname != "img4.gov.taipei" or viewer.scheme != "https":
        raise ValueError("Official record link did not open the expected permit viewer.")
    base = f"https://{viewer.netloc}"
    handler = f"{base}/Handler/ViewerHdlr.ashx"
    # The viewer passes the encoded token through unchanged.
    params = dict(part.split("=", 1) for part in viewer.query.split("&"))
    listing = viewer_post(opener, handler, {"FunctionId": "Q102F05", "ObjParams": params}, viewer_url)
    records = [row for row in listing["ObjParams"]["ntObj"] if row["Col08"] == "13"]
    if not records:
        raise ValueError(f"No public permit stub found for {permit}.")

    images = []
    for row in records:
        detail = viewer_post(opener, f"{base}/Viewer/ListView.aspx", {
            "ClassName": row["Col08_1"], "TypeName": row["Col02_1"],
            "FileKeyMak": row["Col01"], "FileId": row["Col00"], "UserId": params["id"],
            "UserNo": listing["ResultCodeDesc"], "Q_Log": "", "ClassSN": row["Col08"],
        }, viewer_url, form=True)
        pages = viewer_post(opener, handler, {"FunctionId": "Q103F04", "ObjParams": {
            "UserId": params["id"], "FileId": row["Col00"], "ScanUser": "",
            "UserNo": listing["ResultCodeDesc"], "ClassSN": row["Col08"], "Q_Log": "",
        }}, detail)
        for page in pages["ObjParams"]["P_RTN_REFCURE"]:
            # FILEPATH is already encoded by the viewer.
            request = Request(f"{IMAGE_VIEWER}?img={page['FILEPATH']}", headers={"Referer": detail})
            with opener.open(request, timeout=30) as response:
                image = response.read()
            if image.startswith(b"\xff\xd8\xff"):
                extension = "jpg"
            elif image.startswith(b"\x89PNG\r\n\x1a\n"):
                extension = "png"
            elif image.startswith((b"II*\x00", b"MM\x00*")):
                extension = "tif"
            else:
                raise ValueError(f"Viewer did not return a recognized image for {permit}.")
            images.append((extension, image))
    if not images:
        raise ValueError(f"No scan pages found for {permit}.")

    save_permit_pages(permit, images, destinations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--permit", help="Permit number as displayed by the map, such as 055..大安.新.0019")
    source.add_argument("--parcels", type=Path, help="CSV with 行政區,地段,地號 columns")
    parser.add_argument("--out", type=Path, default=Path("results/permits"))
    args = parser.parse_args()
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    permits = defaultdict(set)
    failures = False
    if args.permit:
        permits[args.permit.strip().replace(".Daan.Xin.", ".大安.新.")] = set()
    else:
        try:
            entries = read_list(args.parcels)
        except (OSError, ValueError) as error:
            parser.exit(1, f"{args.parcels}: {error}\n")
        for key in entries:
            try:
                matches = parcel_permits(key)
                print(f"{' '.join(key)}: {', '.join(sorted(matches)) or 'no permit returned'}")
                for permit in matches:
                    permits[permit].add(key)
            except (OSError, ValueError, KeyError) as error:
                print(f"{' '.join(key)}: {error}", file=sys.stderr)
                failures = True
    for permit in sorted(permits):
        try:
            download_permit(opener, permit, args.out, parcels=permits[permit])
        except (OSError, ValueError, KeyError) as error:
            print(f"{permit}: {error}", file=sys.stderr)
            failures = True
    return int(failures)


if __name__ == "__main__":
    raise SystemExit(main())
