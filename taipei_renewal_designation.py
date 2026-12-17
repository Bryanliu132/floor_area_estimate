"""Classify cadastral parcels against Taipei's 115 public renewal layer."""
import json
from math import isclose
from urllib.request import urlopen

from shapely import make_valid, transform, union_all
from shapely.errors import ShapelyError
from shapely.geometry import shape
from shapely.strtree import STRtree

from construction_permit_download import cadastral_boundary
from taipei_zoning_batch import PROJECT

RENEWAL_MAP = "https://cloud.land.gov.taipei/urland/urban.html"
LAYER_URL = "https://maps.land.gov.taipei/urlandmap/%5B115%5Dmap_redevelop_segment_42.json"


def renewal_boundaries():
    with urlopen(LAYER_URL, timeout=20) as response:
        data = json.load(response)
    features = data.get("features")
    if (data.get("type") != "FeatureCollection" or not features
            or data.get("totalFeatures") != len(features)
            or data.get("crs", {}).get("properties", {}).get("name") != "urn:ogc:def:crs:EPSG::4326"):
        raise ValueError("Incomplete or unexpected 115 renewal layer.")
    boundaries = [make_valid(shape(feature["geometry"])) for feature in features]
    if any(boundary.area <= 0 for boundary in boundaries):
        raise ValueError("The 115 renewal layer contains an unusable boundary.")
    return STRtree(boundaries)


def majority_designation(parcel, boundaries):
    parcel = make_valid(parcel)
    projected = transform(parcel, PROJECT, interleaved=False)
    if projected.area <= 0:
        raise ValueError("Parcel polygon has no measurable area.")
    overlaps = boundaries.query(parcel, predicate="intersects")
    covered = union_all([
        projected.intersection(make_valid(transform(boundaries.geometries[index], PROJECT, interleaved=False)))
        for index in overlaps
    ])
    fraction = covered.area / projected.area
    fraction = min(1.0, max(0.0, fraction))
    if isclose(fraction, 0.5, rel_tol=0, abs_tol=1e-8):
        return None, fraction
    return ("Inside" if fraction > 0.5 else "Outside"), fraction


def parcel_designations(keys):
    errors = (OSError, ValueError, KeyError, TypeError, ShapelyError)
    try:
        boundaries = renewal_boundaries()
    except errors as error:
        return {key: (None, None, f"115 layer unavailable: {error}") for key in keys}
    results = {}
    for key in keys:
        try:
            designation, fraction = majority_designation(cadastral_boundary(key), boundaries)
            results[key] = (designation, fraction, "" if designation else "50% overlap; review designation.")
        except errors as error:
            results[key] = (None, None, f"115 overlap unavailable: {error}")
    return results
