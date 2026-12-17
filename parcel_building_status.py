"""Estimate building absence from NLSC land-use observations and permit evidence."""
from construction_permit_download import cadastral_boundary, parcel_permits
from nlsc_cadastral import land_use_at

NLSC_LAND_USE_SOURCE = "https://data.gov.tw/en/datasets/168062"
LIKELY_NO_BUILDING = "likely_no_building"

# Road-related facilities include surface parking but can also include structures.
# Check the city's permit map before
# returning a provisional classification even for an apparently open land use.
OPEN_LAND_USES = {"030501", "030502", "030503", "030504", "030505", "090501"}


def surveyed_building_status(parcel_key, *, no_mapped_permit=False):
    boundary = cadastral_boundary(parcel_key)
    point = boundary.centroid
    if not boundary.contains(point):
        point = boundary.representative_point()
    code, label, month = land_use_at(point.x, point.y)
    status = "needs_review"
    if code in OPEN_LAND_USES and (no_mapped_permit or not parcel_permits(parcel_key, boundary=boundary)):
        status = LIKELY_NO_BUILDING
    return {
        "building_status": status,
        "nlsc_land_use": f"{code} {label}",
        "nlsc_land_use_survey_month": month,
    }
