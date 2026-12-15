"""Look up parcel-level zoning descriptions from Taipei's public search."""
import csv
from functools import lru_cache
import json
import re
import sys
from urllib.request import Request, urlopen

SEARCH_URL = "https://zone.udd.gov.taipei/ZoneSearch.aspx"
HANDLERS = "https://zone.udd.gov.taipei/ashx/"
ZONING_SOURCE_ROW = ("Official Taipei zoning search", SEARCH_URL)
NO_SUBSECTION = {"", "-", "0", "無"}


def post_search(handler, payload):
    request = Request(
        f"{HANDLERS}{handler}.ashx",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json; charset=utf-8", "Referer": SEARCH_URL},
    )
    with urlopen(request, timeout=20) as response:
        result = json.load(response)
    if not result.get("Success") or result.get("Code") != "0000":
        raise ValueError(f"Taipei parcel zoning lookup returned {result.get('Code')}.")
    return json.loads(result["DataInfo"])


@lru_cache(maxsize=1)
def districts():
    return post_search("Query", {"options": "Sec"})


@lru_cache(maxsize=None)
def sections(district_id):
    return post_search("Query", {"options": "AreSec", "secid": district_id})


@lru_cache(maxsize=None)
def subsections(district_id, section_id):
    return post_search("Query", {"options": "AreSub", "secid": district_id, "aresecid": section_id})


def unique_id(rows, name_field, id_field, names):
    matches = {row[id_field] for row in rows if str(row.get(name_field) or "").strip() in names}
    if len(matches) != 1:
        raise ValueError(f"Could not uniquely match {', '.join(sorted(names))} in Taipei's parcel lookup.")
    return str(matches.pop()).removesuffix(".0")


def read_parcel_zoning(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        first = next(csv.reader(file), [])
        if tuple(first) != ZONING_SOURCE_ROW:
            file.seek(0)
        yield from csv.DictReader(file)


def parcel_descriptions(keys):
    descriptions = {}
    requests = []
    by_number = {}
    for key in keys:
        district, section, subsection, lot = key
        try:
            district_id = unique_id(districts(), "SEC", "SECID", {district})
            section_name = section.removesuffix("段")
            section_id = unique_id(sections(district_id), "ARESEC", "ARESECID", {section, section_name})
            names = NO_SUBSECTION if subsection == "-" else {subsection, subsection.removesuffix("小段")}
            subsection_id = unique_id(subsections(district_id, section_id), "AreSub", "AreSubID", names)
        except (OSError, ValueError, KeyError) as error:
            print(f"{' '.join(key)}: Parcel zoning lookup unavailable ({error}).", file=sys.stderr)
            continue
        main, _, sub = lot.partition("-")
        number = len(requests) + 1
        by_number[number] = key
        requests.append({
            "options": "單筆查詢", "num": number, "secid": district_id, "aresecid": section_id,
            "aresubid": subsection_id, "aremno": main, "arepno": sub or "0",
        })

    for start in range(0, len(requests), 20):
        try:
            rows = post_search("QueryZone", requests[start:start + 20])
            for row in rows:
                key = by_number.get(row.get("序號"))
                if not key:
                    continue
                district, section, subsection, lot = key
                if (row.get("行政區") == district and row.get("地段名稱") in {section, section.removesuffix("段")}
                        and str(row.get("客製化小段名稱") or "").strip() in (
                            NO_SUBSECTION if subsection == "-" else {subsection, subsection.removesuffix("小段")}
                        ) and row.get("客製化地號") == lot and row.get("使用分區")):
                    descriptions[key] = row["使用分區"]
        except (OSError, ValueError, KeyError) as error:
            print(f"Parcel zoning lookup unavailable ({error}).", file=sys.stderr)
    return descriptions


def description_kind(description):
    text = description.strip().rstrip("。")
    if any(phrase in text for phrase in ("是否", "俟", "再確定", "尚待")):
        return "review"
    # Ignore parenthetical history when looking for multiple current designations.
    plain = re.sub(r"\([^()]*\)|（[^（）]*）", "", text)
    parts = re.split(r"及|、|與", plain)
    if len(parts) > 1 and all(part.strip().endswith(("區", "用地")) for part in parts):
        return "split"
    if text == plain and re.fullmatch(r"[\u3400-\u9fff0-9]+(?:區|用地)", text):
        return "single"
    return "review"
