"""Read registered Taipei parcel areas from the NLSC land-information lookup."""
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import math
import re
from xml.etree import ElementTree
from urllib.parse import urlencode
from urllib.request import Request, urlopen

LAND_INFO_URL = "https://api.nlsc.gov.tw/S09_Ralid/getLandInfoSect"
MAP_URL = "https://maps.nlsc.gov.tw/T09/mapshow.action"
CODE_URL = "https://api.nlsc.gov.tw/other"
LOCATION_URL = "https://landmaps.nlsc.gov.tw/S_Maps/qryTileMapIndex"


@lru_cache(maxsize=16)
def code_list(path):
    with urlopen(f"{CODE_URL}/{path}", timeout=12) as response:
        try:
            return ElementTree.parse(response).getroot()
        except ElementTree.ParseError as error:
            raise ValueError("NLSC returned an invalid code list.") from error


@lru_cache(maxsize=256)
def section_code(district, section, subsection):
    towns = {item.findtext("townname"): item.findtext("towncode01") for item in code_list("ListTown1/A")}
    if not towns.get(district):
        raise ValueError(f"NLSC could not find district {district}.")
    name = section if subsection == "-" else section + subsection
    matches = {
        (item.findtext("office"), item.findtext("sectcode"))
        for item in code_list(f"ListLandSection/A/{towns[district]}")
        if item.findtext("sectstr") == name
    }
    if len(matches) != 1:
        raise ValueError(f"NLSC could not uniquely match {district} {name}.")
    office, code = matches.pop()
    if not office or not code or not re.fullmatch(r"A[A-Z][0-9]{4}", office + code):
        raise ValueError(f"NLSC returned an invalid section code for {district} {name}.")
    return office + code


def parcel_numbers(section_code, lot):
    section = re.fullmatch(r"A[A-Z]([0-9]{4})", section_code)
    number = re.fullmatch(r"([0-9]{1,4})(?:-([0-9]{1,4}))?", lot)
    if not section or not number:
        raise ValueError(f"Cannot convert Taipei section {section_code} and lot {lot} to NLSC identifiers.")
    return section[1], f"{int(number[1]):04}{int(number[2] or 0):04}"


def registered_area(section_code, lot):
    section, landno = parcel_numbers(section_code, lot)
    request = Request(
        LAND_INFO_URL,
        data=urlencode({"city": "A", "sect": section, "landno": landno}).encode(),
        headers={"Origin": "https://maps.nlsc.gov.tw", "Referer": MAP_URL},
    )
    with urlopen(request, timeout=12) as response:
        result = json.load(response, parse_float=Decimal)
    record = result.get("ralid") if isinstance(result, dict) else None
    if not isinstance(record, dict) or (record.get("AA48"), record.get("AA49")) != (section, landno):
        raise ValueError("NLSC did not return a matching section and parcel number.")
    try:
        area = Decimal(str(record.get("AA10")))
    except InvalidOperation as error:
        raise ValueError("NLSC did not supply a registered area.") from error
    if not area.is_finite() or area <= 0:
        raise ValueError("NLSC returned an invalid registered area.")
    return area


def map_records(**search):
    params = urlencode({**search, "type": "2", "alpah": "0.5f", "callback": "parcel"})
    request = Request(f"{LOCATION_URL}?{params}", headers={"Referer": MAP_URL})
    with urlopen(request, timeout=12) as response:
        payload = response.read().decode("utf-8-sig").strip().removesuffix(";")
    if not payload.startswith("parcel(") or not payload.endswith(")"):
        raise ValueError("Unexpected response from the NLSC parcel map.")
    groups = json.loads(payload[len("parcel("):-1])
    if not isinstance(groups, list):
        raise ValueError("Unexpected records from the NLSC parcel map.")
    return [item for group in groups if isinstance(group, list) for item in group if isinstance(item, dict)]


@lru_cache(maxsize=256)
def parcel_location(district, section, subsection, lot):
    """Return a verified point and the NLSC map's bounds for an exact parcel."""
    code = section_code(district, section, subsection)
    sect, landno = parcel_numbers(code, lot)
    office = code[:2]

    def matches(record):
        return (record.get("office"), record.get("sect"), record.get("landno")) == (office, sect, landno)

    record = next((item for item in map_records(flag=2, office=office, sect=sect, landno=landno)
                   if matches(item)), None)
    if record is None:
        raise ValueError(f"NLSC did not return a matching parcel location for {code} lot {lot}.")
    try:
        x, y, west, south, east, north = (float(record[k]) for k in ("cx", "cy", "lx", "ly", "rx", "ry"))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("NLSC returned an incomplete parcel location.") from error
    if not all(map(math.isfinite, (x, y, west, south, east, north))) or not (west < east and south < north):
        raise ValueError("NLSC returned invalid parcel bounds.")
    # A bounding box's center can fall off an irregular parcel. Confirm the
    # point by parcel number before using it to associate city permit records.
    points = [(x, y)]
    points.extend((west + (east - west) * dx, south + (north - south) * dy)
                  for dx in (0.25, 0.5, 0.75) for dy in (0.25, 0.5, 0.75))
    for longitude, latitude in dict.fromkeys((round(x, 6), round(y, 6)) for x, y in points):
        if any(map(matches, map_records(flag=1, city="A", x=longitude, y=latitude))):
            return (longitude, latitude), (west, south, east, north)
    raise ValueError(f"NLSC could not verify an interior point for {code} lot {lot}.")


def land_use_at(longitude, latitude):
    """Return NLSC survey code, label and survey month for an interior point."""
    url = f"{CODE_URL}/LandUsePointQuery/{longitude:.7f}/{latitude:.7f}/4326"
    with urlopen(url, timeout=12) as response:
        try:
            items = ElementTree.parse(response).getroot().findall("ITEM")
        except ElementTree.ParseError as error:
            raise ValueError("NLSC returned an invalid land-use survey response.") from error
    if len(items) != 1:
        raise ValueError("NLSC did not return a unique land-use survey record.")
    item = items[0]
    code = item.findtext("Lcode_C3") or item.findtext("LCODE") or ""
    label = (item.findtext("NAME") or "").strip()
    year, month = item.findtext("LYEAR", ""), item.findtext("LMONTH", "")
    if not re.fullmatch(r"[0-9]{6}", code) or not label:
        raise ValueError("NLSC did not return a usable land-use classification.")
    survey_month = f"{year}-{int(month):02}" if year.isdecimal() and month.isdecimal() else ""
    return code, label, survey_month
