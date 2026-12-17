"""Run the parcel pipeline and build a portable floor-area bonus workbook."""
import argparse
from collections import defaultdict
from copy import copy
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from parcel_building_status import LIKELY_NO_BUILDING, NLSC_LAND_USE_SOURCE
from parcel_land_area_pipeline import PROJECT, REPORT_NAME
from taipei_parcel_export import capture_parcel_export
from taipei_zoning_batch import read_list
from taipei_renewal_designation import RENEWAL_MAP

WORKBOOK_NAME = "floor_area_bonus_estimate.xlsx"
AREA_FORMAT = '#,##0.00##'
PERCENT_FORMAT = '0.00%'
SOURCES = [
    ("Taipei 115 renewal designation map", RENEWAL_MAP),
    ("NLSC land-use point query", NLSC_LAND_USE_SOURCE),
    ("Reference workbook", "https://docs.google.com/spreadsheets/d/1Mc2guCOgniPxJpxgsAZkzLKtLAtcTfQXcbh9c1YsrVo/edit"),
    ("National regulations, English notes", "https://docs.google.com/document/d/1D3uZqbUd-a-B7TXOGDclQZsQExwf9mMp8_Eiy8bbXsQ/edit"),
    ("Taipei regulations, English notes", "https://docs.google.com/document/d/1gwdBsv73kM6EJW0Rr35n3eeWfOD3Sqwsrhlv8xBbq7w/edit"),
    ("National regulations, official text", "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=D0070027"),
    ("Urban Renewal Act, Article 65", "https://law.moj.gov.tw/LawClass/LawSingle.aspx?pcode=D0070008&flno=65"),
    ("Taipei regulations and Article 2 schedule", "https://laws.gov.taipei/Law/LawSearch/LawArticleContent/FL036875"),
    ("Taipei land use zoning ordinance", "https://laws.gov.taipei/Law/LawSearch/LawArticleContent/FL003962"),
]
# Standard values transcribed from the supplied chart. Project-specific rules can override these.
ZONE_RATES = [
    ("第一種住宅區", "Residential Zone 1", 60, 30),
    ("第二種住宅區", "Residential Zone 2", 120, 35),
    ("第二種住宅區之一", "Residential Zone 2-1", 160, 35),
    ("第二種住宅區之二", "Residential Zone 2-2", 225, 35),
    ("第三種住宅區", "Residential Zone 3", 225, 45),
    ("第三種住宅區之一", "Residential Zone 3-1", 300, 45),
    ("第三種住宅區之二", "Residential Zone 3-2", 400, 45),
    ("第四種住宅區", "Residential Zone 4", 300, 50),
    ("第四種住宅區之一", "Residential Zone 4-1", 400, 50),
    ("第一種商業區", "Commercial Zone 1", 360, 55),
    ("第二種商業區", "Commercial Zone 2", 630, 65),
    ("第三種商業區", "Commercial Zone 3", 560, 65),
    ("第四種商業區", "Commercial Zone 4", 800, 75),
    ("第二種工業區", "Industrial Zone 2", 200, 45),
    ("第三種工業區", "Industrial Zone 3", 300, 55),
    ("行政區", "Administrative Zone", 400, 35),
    ("文教區", "Cultural and Educational Zone", 240, 35),
    ("倉庫區", "Warehouse Zone", 300, 55),
    ("風景區", "Scenic Zone", 60, 15),
]
RATE_FOR_ZONE = {name: (english, far, coverage) for name, english, far, coverage in ZONE_RATES}


def estimate_zone(zone):
    """Return the chart rate and basis for an unqualified or explicitly supported scenario."""
    if zone in RATE_FOR_ZONE:
        return (*RATE_FOR_ZONE[zone], "Chart rate")
    leading_zone, separator, condition = zone.replace("，", ",").partition(",")
    if separator and condition.strip().startswith("但是否在道路用地") and leading_zone in RATE_FOR_ZONE:
        return (*RATE_FOR_ZONE[leading_zone], "Provisional: whole parcel at stated zoning")
    normalized = zone.translate(str.maketrans("（）壹貳參肆", "()一二三四"))
    original_zones = re.findall(r"\(\s*原(?:屬|為)\s*([^()]+?)\s*\)", normalized)
    if len(original_zones) == 1 and original_zones[0] in RATE_FOR_ZONE:
        return (*RATE_FOR_ZONE[original_zones[0]], "Original zoning (conditional designation)")
    return zone, None, None, "FAR required"


def number(value):
    if not value:
        return None
    try:
        result = Decimal(value)
    except InvalidOperation:
        return None
    return result if result.is_finite() and result > 0 else None


def permit_issue_year(permit):
    """Taipei occupancy permit IDs start with the ROC issue year."""
    match = re.fullmatch(r"([0-9]{2,3})\.使\.{3}[0-9]{4}", permit or "")
    return 1911 + int(match[1]) if match and int(match[1]) > 0 else None


def load_parcels(path):
    lots = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            lots[tuple(row[field] for field in ("district", "section", "parcel_number"))].append(row)
    if not lots:
        raise ValueError("The parcel land-area report has no parcels.")
    return lots


def editable(cell, note=None):
    cell.fill = PatternFill("solid", fgColor="FFF2CC")
    if note:
        cell.comment = Comment(note, "Input guidance")


def header(sheet, row, first, last):
    for cells in sheet.iter_rows(min_row=row, max_row=row, min_col=first, max_col=last):
        for cell in cells:
            cell.fill = PatternFill("solid", fgColor="17365D")
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(vertical="center", wrap_text=True)


def widths(sheet, sizes):
    for column, size in enumerate(sizes, 1):
        sheet.column_dimensions[get_column_letter(column)].width = size


def validate_choice(sheet, cells, choices):
    validation = DataValidation(type="list", formula1='"' + ",".join(choices) + '"',
                                allow_blank=True, showErrorMessage=True)
    sheet.add_data_validation(validation)
    validation.add(cells)


def source_tabs(book, report_path):
    inputs = book.create_sheet("Inputs and Sources")
    inputs.append(["Input", "Source or action"])
    for row in [
        ("Imported per parcel", "District, section, parcel number, zoning description, cadastral area and its source, occupancy permit ID, permit site area, OCR status and scan."),
        ("Current FAR", "The chart supplies standard FAR. Conditional designations use the stated original zoning. The estimate applies the stated zoning to the whole lot pending a road boundary check. Other unresolved or split designations require a verified weighted FAR."),
        ("Occupancy permit issue date and stories", "Stories come from use-permit OCR. Enter a verified issue date if the year encoded in the permit ID does not resolve the 30-year test."),
        ("Permit Sites", "One row per occupancy permit. Bonus Review previews allocation by listed cadastral share. Confirm the full site scope and denominator before using the permit base proxy."),
        ("Original FAR", "Enter the applicable original FAR per parcel. The allocated site area × original FAR is a proxy, not the legally approved original building floor area under national Article 3."),
        ("Parcel eligibility", "Article 6 estimates 8% of allocated permit site area times original FAR. The estimate uses the listed cadastral denominator and current FAR until you enter verified inputs. Review building presence and eligibility and override the structural rate where needed."),
        ("Building eligibility estimate", "A provisional Exclude can be prefilled for parcels with an NLSC open-land reading at the parcel center and no matched construction permit. Review the survey date and clear Exclude if building presence is uncertain."),
        ("Disaster prevention", "30% times allocated use-permit site area divided by cadastral area. The rate applies to current base floor area. Shared permits are allocated across parcels. Enter a zero rate in Bonus Review column S if a parcel is confirmed inapplicable."),
        ("Taipei Article 2 III(2)", "A linked use permit supports the lawful-building estimate. As of today, eligible four-story buildings receive 2%, and five-story buildings receive 4%, of allocated permit site area times current FAR. An issue year alone settles age only outside the 30th anniversary year. Enter an exact date for that year or mark confirmed ineligible sites Exclude in Bonus Review E."),
        ("Article 14 designation", "Column W uses only Taipei’s 115 renewal layer. More than half of the parcel inside is Inside. Less than half is Outside. Ties and unavailable boundaries leave the designation blank for review. Column V uses today’s date and the designation in column W."),
        ("Project design and awards", "Enter requested rates, architect-certified pedestrian bonus area in Bonus Application F16, and the transfer of development rights percentage in E22. Enter zero for a reviewed inapplicable item."),
        ("Limits and stacking", "Review project-specific limits and which bonus categories may be combined."),
        ("Blank estimates", "Missing input stays blank. Known subtotals are provided separately from complete totals."),
        ("Input report", str(report_path)),
        *SOURCES,
    ]:
        inputs.append(row)
        if row[1].startswith("https://"):
            cell = inputs.cell(inputs.max_row, 2)
            cell.hyperlink = row[1]
            cell.style = "Hyperlink"
        else:
            inputs.cell(inputs.max_row, 2).alignment = Alignment(wrap_text=True, vertical="center")
            inputs.row_dimensions[inputs.max_row].height = 32
    widths(inputs, [34, 112])
    header(inputs, 1, 1, 2)
    inputs.freeze_panes = "B2"

    rates = book.create_sheet("Zone Rates")
    rates.append(["Official designation", "English name", "Chart FAR", "Chart coverage"])
    for name, english, far, coverage in ZONE_RATES:
        rates.append([name, english, far / 100, coverage / 100])
        for column in (3, 4):
            rates.cell(rates.max_row, column).number_format = PERCENT_FORMAT
    widths(rates, [23, 34, 17, 19])
    header(rates, 1, 1, 4)
    rates.freeze_panes = "C2"


def permit_sites(book, lots):
    sheet = book.create_sheet("Permit Sites")
    sheet.append(["Occupancy permit", "OCR site area (m²)", "Verified site area override (m²)",
                  "Site area used (m²)", "Listed cadastral area (m²)", "Verified allocation denominator (m²)",
                  "Review note"])
    groups = defaultdict(list)
    for rows in lots.values():
        if len(rows) == 1 and rows[0]["use_permit_id"]:
            groups[rows[0]["use_permit_id"]].append(rows[0])
    permit_rows = {}
    for permit, members in sorted(groups.items()):
        areas = {number(member.get("use_permit_land_area_m2")) for member in members}
        cadastral = [number(member.get("cadastral_land_area_m2")) for member in members]
        area = areas.pop() if len(areas) == 1 else None
        i = sheet.max_row + 1
        permit_rows[permit] = i
        states = sorted({member.get("area_source", "") for member in members} - {""})
        sheet.append([permit, area, None, f'=IF(ISNUMBER(C{i}),C{i},IF(ISNUMBER(B{i}),B{i},""))',
                      sum(cadastral) if all(cadastral) else None, None,
                      f"{len(members)} listed parcel(s). Confirm site scope and denominator. "
                      + (f"Area source: {', '.join(states)}." if states else "")])
        for col in (3, 6):
            editable(sheet.cell(i, col))
        for col in range(2, 7):
            sheet.cell(i, col).number_format = AREA_FORMAT
    widths(sheet, [24, 20, 23, 21, 23, 26, 74])
    sheet.row_dimensions[1].height = 34
    header(sheet, 1, 1, 7)
    sheet.freeze_panes = "B2"
    return permit_rows


def bonus_review(sheet, lots, permit_rows):
    sheet.append(["Occupancy permit no.", "Issue date", "Stories", "Parcel no.", "Building eligibility (Taipei Art. 2 · III(2))",
                  "Cadastral area (m²)",
                  "Zoning district", "Current FAR used", "Current base area (m²)", "Permit site area (m²)",
                  "Original FAR", "Permit base proxy (m²)", "Disaster prevention (m²)", "Structural safety (m²)",
                  "Lawful-building bonus (m²)", "Timing bonus (m²)", "Review note", "Current FAR override",
                  "Disaster rate", "Structural rate (National Art. 6)", "Lawful-building rate (Taipei Art. 2)",
                  "Timing rate (National Art. 14)", "Designation (National Art. 14)",
                  "District", "Section", "Scan path", "Official zoning", "Chart coverage",
                  "Cadastral source", "Permit area status", "Current FAR basis", "Estimated permit allocation (m²)",
                  "Article 6 permit base estimate (m²)", "115 renewal overlap",
                  "Use permit issue year", "III(2) site base (m²)"])
    for i, ((district, section, parcel), rows) in enumerate(lots.items(), 2):
        row = rows[0]
        designation = row.get("renewal_115_designation")
        if designation not in ("Inside", "Outside"):
            designation = None
        try:
            overlap = float(row.get("renewal_115_overlap") or "nan")
        except ValueError:
            overlap = None
        if overlap is not None and not 0 <= overlap <= 1:
            overlap = None
        renewal_note = row.get("renewal_115_note", "Regenerate the parcel report for 115 renewal overlap.")
        permit = row["use_permit_id"] if len(rows) == 1 else None
        site = permit_rows.get(permit)
        zone = row.get("zone", "").strip().rstrip("。")
        english, far, coverage, basis = estimate_zone(zone)
        chart_far = f"{far / 100:g}" if far else '""'
        if len(rows) > 1:
            note = "Multiple occupancy permits. Verify parcel-to-permit assignment and allocation."
        elif not site:
            note = "No occupancy permit linked. Verify whether parcel-based bonuses apply."
        else:
            note = "Confirm historical FAR and permit allocation inputs."
        likely_no_building = not permit and row.get("building_status") == LIKELY_NO_BUILDING
        if likely_no_building:
            note = (f"Likely no building. NLSC: {row['nlsc_land_use']} "
                    f"({row['nlsc_land_use_survey_month'] or 'survey date unavailable'}). "
                    "No mapped construction permit. Review provisional exclusion.")
        if far is None:
            note += " Verify current FAR for conditional, split or unmapped zoning."
        elif basis.startswith("Provisional"):
            note += " Review provisional zoning or enter a verified FAR override."
        if renewal_note:
            note += f" {renewal_note}"
        site_area = f'=IF(ISNUMBER(\'Permit Sites\'!D{site}),\'Permit Sites\'!D{site},"")' if site else None
        proxy = (f'=IF(AND(ISNUMBER(F{i}),ISNUMBER(J{i}),ISNUMBER(K{i}),'
                 f'ISNUMBER(\'Permit Sites\'!F{site}),ISNUMBER(\'Permit Sites\'!E{site}),'
                 f'\'Permit Sites\'!F{site}>0,\'Permit Sites\'!E{site}>0,'
                 f'\'Permit Sites\'!F{site}>=\'Permit Sites\'!E{site}),'
                 f'F{i}/\'Permit Sites\'!F{site}*J{i}*K{i},"")') if site else None
        bonus = [
            f'=IF(ISNUMBER({rate}{i}),IF({rate}{i}=0,0,IF(ISNUMBER({base}{i}),{base}{i}*{rate}{i},"")),"")'
            for rate, base in (("S", "I"), ("T", "AG"), ("U", "AJ"))
        ]
        disaster_rate = (f'=IF(AND(ISNUMBER(AF{i}),ISNUMBER(F{i}),F{i}>0),'
                         f'AF{i}/F{i}*\'Bonus Application\'!$D$21,"")')
        if likely_no_building:
            disaster_rate = f'=IF(E{i}="Exclude",0,"")'
        structural_rate = "='Bonus Application'!$D$7" if any(r["use_permit_id"] for r in rows) else 0
        timing_rate = (f"=IF(W{i}=\"Inside\",IF(ISNUMBER('Bonus Application'!$D$12),'Bonus Application'!$D$12,\"\"),"
                       f"IF(AND(W{i}=\"Outside\",ISNUMBER('Bonus Application'!$D$13)),'Bonus Application'!$D$13,\"\"))")
        timing = (f'=IF(ISNUMBER(V{i}),IF(V{i}=0,0,IF(AND(ISNUMBER(I{i}),'
                  f'OR(W{i}="Inside",W{i}="Outside")),I{i}*V{i},"")),"")')
        allocation = None
        structural_base = None
        if site:
            listed = f"'Permit Sites'!E{site}"
            verified = f"'Permit Sites'!F{site}"
            denominator = f"IF(ISNUMBER({verified}),{verified},{listed})"
            allocation = (f'=IF(AND(ISNUMBER(F{i}),ISNUMBER(J{i}),ISNUMBER({listed}),'
                          f'{listed}>0,{denominator}>={listed}),F{i}/{denominator}*J{i},"")')
            structural_base = (f'=IF(ISNUMBER(AF{i}),IF(ISNUMBER(K{i}),AF{i}*K{i},'
                               f'IF(ISNUMBER(H{i}),AF{i}*H{i},"")),"")')
        # The exact date takes precedence. A year alone brackets the anniversary.
        old_enough = (f'IF(B{i}<>"",--(TODAY()>=DATE(YEAR(B{i})+30,MONTH(B{i}),DAY(B{i}))),'
                      f'IF(ISNUMBER(AI{i}),IF(YEAR(TODAY())-AI{i}>30,1,'
                      f'IF(YEAR(TODAY())-AI{i}<30,0,"")),""))')
        lawful_rate = (f'=IF(E{i}="Exclude",0,IF(OR(A{i}="",C{i}=""),"",'
                       f'IF(AND(C{i}<>4,C{i}<>5),0,'
                       f'IF({old_enough}="","",({old_enough})*IF(C{i}=4,0.02,0.04)))))')
        lawful_base = f'=IF(AND(ISNUMBER(AF{i}),ISNUMBER(H{i})),AF{i}*H{i},"")'
        stories = number(row.get("above_ground_floors")) if permit else None
        sheet.append([permit, None, stories, parcel, "Exclude" if likely_no_building else None,
                      number(row.get("cadastral_land_area_m2")), english,
                      f'=IF(ISNUMBER(R{i}),R{i},{chart_far})',
                      f'=IF(AND(ISNUMBER(F{i}),ISNUMBER(H{i})),F{i}*H{i},"")',
                      site_area, None, proxy, *bonus, timing, note, None, disaster_rate, structural_rate, lawful_rate, timing_rate, designation,
                      district, section, row.get("scan") if permit else None, zone,
                      coverage / 100 if coverage else None, row.get("cadastral_area_source"),
                      row.get("area_source") if len(rows) == 1 else "ambiguous_permit",
                      f'=IF(ISNUMBER(R{i}),"Verified override","{basis}")', allocation, structural_base, overlap,
                      permit_issue_year(permit), lawful_base])
        for col in (2, 3, 11, 18, 19, 20, 23):
            editable(sheet.cell(i, col))
        if stories is not None:
            sheet[f"C{i}"].comment = Comment(
                f"Use permit OCR: {row.get('floor_ocr_text', '')}\n{row.get('floor_ocr_scan', '')}",
                "Permit OCR",
            )
        editable(sheet[f"S{i}"], "Calculated from allocated permit area. Enter 0 if the parcel is confirmed inapplicable.")
        editable(sheet[f"T{i}"], "Defaults to the reference rate for a parcel with a linked occupancy permit, and zero otherwise. Override after verifying building presence and eligibility.")
        editable(sheet[f"E{i}"], "Select Exclude for a confirmed vacant or otherwise ineligible site. Clear any provisional exclusion if needed.")
        sheet[f"B{i}"].number_format = "yyyy-mm-dd"
        for col in ("H", "K", "R", "S", "T", "U", "V", "AB", "AH"):
            sheet[f"{col}{i}"].number_format = PERCENT_FORMAT
        for col in ("F", "I", "J", "L", "M", "N", "O", "P", "AF", "AG", "AJ"):
            sheet[f"{col}{i}"].number_format = AREA_FORMAT
    last = sheet.max_row
    total = last + 1
    sheet.cell(total, 1, "Complete totals")
    for col in ("F", "I", "M", "N", "O", "P"):
        sheet[f"{col}{total}"] = f'=IF(COUNT({col}2:{col}{last})={last - 1},SUM({col}2:{col}{last}),"")'
        sheet[f"{col}{total}"].number_format = AREA_FORMAT
    sheet.cell(total + 1, 1, "Known subtotals")
    for col in ("F", "I", "L", "M", "N", "O", "P", "AF", "AG", "AJ"):
        sheet[f"{col}{total+1}"] = f'=SUM({col}2:{col}{last})'
        sheet[f"{col}{total+1}"].number_format = AREA_FORMAT
    widths(sheet, [23, 16, 10, 13, 26, 17, 31, 14, 18, 18, 15, 18, 18, 18, 18, 18, 65,
                   18, 15, 15, 15, 15, 16, 13, 24, 56, 55, 17, 25, 22, 45, 23, 25, 20, 18, 21])
    sheet.freeze_panes = "F2"
    sheet.auto_filter.ref = f"A1:AJ{last}"
    validate_choice(sheet, f"W2:W{last}", ("Inside", "Outside"))
    validate_choice(sheet, f"E2:E{last}", ("Exclude",))
    sheet.row_dimensions[1].height = 48
    header(sheet, 1, 1, 36)
    header(sheet, total, 1, 36)
    return last, total


def bonus_application(sheet, name, last, total):
    review = "'Bonus Review'"
    sheet.merge_cells("A1:G1")
    sheet["A1"] = f"{name} Project — Floor Area Bonus Estimate (English)"
    sheet.merge_cells("A2:G2")
    sheet["A2"] = "Yellow cells take verified project inputs. Enter zero for a reviewed inapplicable bonus."
    sheet.merge_cells("A3:G3")
    sheet["A3"] = "Running totals include entered and calculated bonuses. Blank inputs contribute zero until filled."
    sheet.merge_cells("A4:G4")
    sheet["A4"] = (f'=IF(COUNTIF({review}!AE2:AE{last},"Provisional:*")>0,'
                   '"Base estimate includes provisional FAR. Review the FAR basis on Bonus Review.",'
                   '"Base estimate uses chart rates or verified overrides.")')
    sheet["E5"] = "Base floor area estimate (m²)"
    sheet["F5"] = f'=IF(ISNUMBER({review}!I{total}),{review}!I{total},"")'
    sheet["G5"] = '=IF(ISNUMBER(F5),F5*0.3025,"")'
    sheet["G5"].comment = Comment("Base floor area estimate in ping.", "Input guidance")
    sheet["A5"] = "Known base subtotal (m²)"
    sheet["B5"] = f"={review}!I{total+1}"
    for col, name in enumerate(("Authority / assessment factor", "Bonus item", "Eligibility or basis", "Reference rate",
                                "Requested %", "Requested m²", "Requested ping"), 1):
        sheet.cell(6, col, name)
    items = {
        7: ("National Art. 6", "Structural safety below minimum grade", "Allocated permit site area × original FAR estimate", .08),
        8: ("National Art. 10", "Green building", "Reference scenario: Silver", .06),
        9: ("National Art. 11", "Smart building", "Reference scenario: Silver", .06),
        10: ("National Art. 12", "Accessible design", "Reference scenario: Grade 2", .03),
        11: ("National Art. 13", "Seismic design", "Reference scenario: seismic design label", .10),
        12: ("National Art. 14", "Timing bonus", "Inside designated area", None),
        13: ("National Art. 14", "Timing bonus", "Outside designated area", None),
        15: ("Stormwater Control\nTaipei Art. 2 · I(2)", "Stormwater runoff control", "Verify qualifying storage capacity", .01),
        16: ("Pedestrian Access\nTaipei Art. 2 · I(3)", "Public pedestrian passage or arcade", "Architect-certified bonus floor area", None),
        17: ("Building Design Review\nTaipei Art. 2 · I(4)", "Architectural planning and design", "Verify approved review criteria", .03),
        18: ("Lawful Building Renewal\nTaipei Art. 2 · III(2)", "Lawful-building renewal", "Age 30+ as of today. Review eligibility and site allocation.", "2% / 4%"),
    }
    for i, values in items.items():
        for col, value in enumerate(values, 1):
            sheet.cell(i, col, value)
    for i in range(15, 19):
        sheet[f"A{i}"].hyperlink = "https://laws.gov.taipei/Law/File/0000350269"
    for i in (8, 9, 10, 11, 15, 17):
        editable(sheet[f"E{i}"], "Enter the applicable requested rate as a percentage, or 0 if inapplicable.")
        sheet[f"F{i}"] = f'=IF(AND(ISNUMBER(E{i}),ISNUMBER($F$5)),E{i}*$F$5,"")'
    sheet["F7"] = f'=IF(ISNUMBER({review}!N{total}),{review}!N{total},"")'
    sheet["F18"] = f'=IF(COUNT({review}!O2:O{last})>0,{review}!O{total+1},"")'
    sheet["C18"] = (f'=IF(ISNUMBER({review}!O{total}),"Age 30+ as of today. Review site allocation.",'
                    '"Known bonus only. Check unresolved parcels on Bonus Review.")')
    # Taipei's Article 14 review checklist uses May 16 as the exclusive cutoff.
    for i, first_rate, second_rate in ((12, 0.10, 0.05), (13, 0.07, 0.035)):
        sheet[f"D{i}"] = (
            f'=IF(TODAY()<DATE(2019,5,15),0,'
            f'IF(TODAY()<DATE(2024,5,16),{first_rate},IF(TODAY()<DATE(2029,5,16),{second_rate},0)))'
        )
    for i, designation in ((12, "Inside"), (13, "Outside")):
        sheet[f"F{i}"] = (f'=IF(ISNUMBER({review}!P{total}),SUMIF({review}!W2:W{last},'
                          f'"{designation}",{review}!P2:P{last}),"")')
    for i, start, end, label in ((14, 7, 13, "National urban renewal subtotal"),
                                 (19, 15, 18, "Taipei urban renewal subtotal")):
        sheet[f"B{i}"] = label
        sheet[f"F{i}"] = f'=IF(COUNT(F{start}:F{end})={end-start+1},SUM(F{start}:F{end}),"")'
    sheet["F19"] = f'=IF(AND(COUNT(F15:F18)=4,ISNUMBER({review}!O{total})),SUM(F15:F18),"")'
    editable(sheet["F16"], "Enter architect-certified bonus floor area in m², or 0 if inapplicable.")
    editable(sheet["E22"], "Enter transfer of development rights as a percentage of base floor area, or 0% if inapplicable.")
    sheet["F22"] = '=IF(AND(ISNUMBER(E22),ISNUMBER($F$5)),E22*$F$5,"")'
    for i, label in {20: "Urban renewal bonus", 21: "Disaster prevention",
                     22: "Transfer of development rights", 23: "Combined bonus",
                     24: "Base plus combined bonus"}.items():
        sheet[f"B{i}"] = label
    sheet["D21"] = 0.30
    sheet["C21"] = (f'=IF(ISNUMBER({review}!M{total}),"30% × permit-to-cadastral area ratio",'
                    '"Known bonus only. Check unresolved parcels on Bonus Review.")')
    sheet["F21"] = f'=IF(COUNT({review}!M2:M{last})>0,{review}!M{total+1},"")'
    sheet["F20"] = '=SUM(F7:F13,F15:F18)'
    sheet["F23"] = '=SUM(F20:F22)'
    sheet["C23"] = (f'=IF(AND(COUNT(F14,F19,F22)=3,ISNUMBER({review}!M{total})),"",'
                    '"Running estimate. Bonus inputs are incomplete.")')
    sheet["F24"] = '=IF(AND(ISNUMBER(F5),ISNUMBER(F23)),F5+F23,"")'
    for i in range(7, 25):
        if i not in {8, 9, 10, 11, 15, 17, 22}:
            sheet[f"E{i}"] = f'=IF(AND(ISNUMBER(F{i}),ISNUMBER($F$5),$F$5>0),F{i}/$F$5,"")'
        sheet[f"G{i}"] = f'=IF(ISNUMBER(F{i}),F{i}*0.3025,"")'
        for col in ("D", "E"):
            sheet[f"{col}{i}"].number_format = PERCENT_FORMAT
        for col in ("F", "G"):
            sheet[f"{col}{i}"].number_format = AREA_FORMAT
    for addr in ("B5", "F5", "G5"):
        sheet[addr].number_format = AREA_FORMAT
    widths(sheet, [22, 48, 44, 14, 17, 18, 18])
    for row in range(7, 25):
        sheet.row_dimensions[row].height = 48 if 15 <= row <= 18 else 32
        for col in (1, 2, 3):
            sheet.cell(row, col).alignment = Alignment(wrap_text=True, vertical="center")
    for row in (6, 14, 19, 20, 23, 24):
        header(sheet, row, 1, 7)
    header(sheet, 1, 1, 7)
    sheet.row_dimensions[1].height = 32
    sheet.freeze_panes = "D7"


def add_chinese_titles(book):
    """Add Traditional Chinese translations within the existing title cells."""
    def title(sheet, address, chinese):
        cell = sheet[address]
        cell.value = f"{cell.value}\n{chinese}"
        alignment = copy(cell.alignment)
        alignment.wrap_text = True
        alignment.vertical = "center"
        cell.alignment = alignment

    column_titles = {
        "Bonus Application": (6, [
            "法規條文／評定因素", "獎勵項目", "申請條件或計算依據", "獎勵額度",
            "申請獎勵(%)", "申請獎勵(㎡)", "申請獎勵(坪)",
        ]),
        "Bonus Review": (1, [
            "使照號碼", "發照日", "樓層", "地號", "建築物獎勵資格（臺北市第二條附表三、二）",
            "現況地籍土地面積（㎡）", "使用分區", "現況容積率", "現況基準容積（㎡）",
            "使照土地面積（㎡）", "容積率（原建築容積檢討）", "使照基準容積估算（㎡）",
            "防災都更獎勵（㎡）", "結構安全性能未達最低等級（㎡）",
            "合法建築物更新獎勵（㎡）", "時程獎勵（㎡）", "檢討備註", "現況容積率修正",
            "防災都更獎勵率", "結構安全獎勵率（中央第六條）", "促進都市更新獎勵率（臺北市第二條）",
            "時程獎勵率（中央第十四條）", "公劃更新地區（中央第十四條）",
            "行政區", "地段及小段", "使照影像路徑", "官方使用分區", "建蔽率",
            "地籍面積來源", "使照面積辨識狀態", "現況容積率依據", "使照土地面積分攤估算（㎡）",
            "第六條使照基準容積估算（㎡）", "115年公劃更新地區重疊比例", "使照發照年",
            "促進都市更新（二）基準容積（㎡）",
        ]),
        "Permit Sites": (1, [
            "使照號碼", "OCR辨識基地面積（㎡）", "基地面積確認值（㎡）", "採用基地面積（㎡）",
            "所列地籍土地面積（㎡）", "確認分攤基準面積（㎡）", "檢討備註",
        ]),
        "Inputs and Sources": (1, ["輸入資訊", "資料來源或操作說明"]),
        "Zone Rates": (1, ["官方使用分區", "英文名稱", "表列容積率", "表列建蔽率"]),
    }
    for sheet_name, (row, translations) in column_titles.items():
        sheet = book[sheet_name]
        for col, chinese in enumerate(translations, 1):
            title(sheet, f"{get_column_letter(col)}{row}", chinese)
        sheet.row_dimensions[row].height = 72 if sheet_name == "Bonus Review" else 46

    application = book["Bonus Application"]
    row_titles = {
        "A1": "獎勵容積分析表", "A5": "已知基準容積小計（㎡）",
        "E5": "基準容積估算（㎡）",
        "A7": "中央第六條", "B7": "經結構安全性能評估結果未達最低等級",
        "A8": "中央第十條", "B8": "綠建築獎勵", "C8": "參考情境：銀級",
        "A9": "中央第十一條", "B9": "智慧建築獎勵", "C9": "參考情境：銀級",
        "A10": "中央第十二條", "B10": "無障礙環境設計", "C10": "參考情境：第二級",
        "A11": "中央第十三條", "B11": "建築物耐震設計", "C11": "參考情境：耐震設計標章",
        "A12": "中央第十四條", "B12": "時程獎勵", "C12": "劃定應實施更新之地區",
        "A13": "中央第十四條", "B13": "時程獎勵", "C13": "未經劃定應實施更新之地區",
        "B14": "都更合計（中央）",
        "A15": "臺北市第二條附表一、建築規劃設計（二）", "B15": "雨水流出抑制設施",
        "A16": "臺北市第二條附表一、建築規劃設計（三）", "B16": "留設供人行走之地面道路或騎樓",
        "A17": "臺北市第二條附表一、建築規劃設計（四）", "B17": "建築設計符合通案重要審議原則",
        "A18": "臺北市第二條附表三、促進都市更新（二）", "B18": "合法建築物更新獎勵",
        "B19": "都更合計（臺北市）", "B20": "都更合計（中央＋臺北市）",
        "B21": "防災都更獎勵", "B22": "容積移轉",
        "B23": "獎勵容積合計", "B24": "基準容積及獎勵容積合計",
    }
    for address, chinese in row_titles.items():
        title(application, address, chinese)
    application.row_dimensions[1].height = 46
    application.row_dimensions[5].height = 60
    for row in range(7, 25):
        application.row_dimensions[row].height = 96 if 15 <= row <= 18 else 46

    review = book["Bonus Review"]
    title(review, f"A{review.max_row - 1}", "合計（完整）")
    title(review, f"A{review.max_row}", "已知小計")
    review.row_dimensions[review.max_row - 1].height = 32
    review.row_dimensions[review.max_row].height = 32

    source_titles = [
        "每筆地號匯入資料", "現況容積率", "使照發照日及樓層", "使照基地資料", "原建築容積率",
        "地號獎勵資格", "建築物資格估算", "防災都更獎勵", "臺北市第二條附表三、促進都市更新（二）",
        "第十四條公劃更新地區", "建築設計與獎勵", "獎勵限制及併計", "未完成估算", "輸入報表",
        "臺北市115年公劃更新地區圖", "國土利用現況點位查詢", "參考獎勵估算表",
        "中央法規英文說明", "臺北市法規英文說明", "中央都市更新建築容積獎勵辦法",
        "都市更新條例第六十五條", "臺北市都市更新建築容積獎勵辦法及第二條附表",
        "臺北市土地使用分區管制自治條例",
    ]
    sources = book["Inputs and Sources"]
    for row, chinese in enumerate(source_titles, 2):
        title(sources, f"A{row}", chinese)
        sources.row_dimensions[row].height = max(sources.row_dimensions[row].height or 0, 46)


def build_workbook(report_path, output, parcel_csv):
    lots = load_parcels(report_path)
    keys = read_list(parcel_csv)
    report_keys = {(district, section + ("" if subsection == "-" else subsection), parcel)
                   for district, section, subsection, parcel in keys}
    if lots.keys() != report_keys:
        raise ValueError("The report's parcels do not match the input parcel list.")
    book = Workbook()
    book.calculation.calcMode = "auto"
    application = book.active
    application.title = "Bonus Application"
    review = book.create_sheet("Bonus Review")
    permit_rows = permit_sites(book, lots)
    last, total = bonus_review(review, lots, permit_rows)
    bonus_application(application, parcel_csv.stem, last, total)
    source_tabs(book, report_path)
    add_chinese_titles(book)
    for sheet in book:
        sheet.sheet_view.showGridLines = False
    # Prevent a partial XLSX from replacing a completed workbook.
    with NamedTemporaryFile(suffix=".xlsx", dir=output.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        book.save(temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, help="Parcel list CSV")
    parser.add_argument("--from-map", metavar="PROJECT",
                        help="Select parcels on the Taipei renewal map and save the input CSV under the project name")
    parser.add_argument("--out-dir", type=Path, default=Path("results"))
    parser.add_argument("--reuse-permits", action="store_true", help="Reuse saved permit scans")
    parser.add_argument("--captcha-in-terminal", action="store_true", help="Enter any CAPTCHA manually in the terminal")
    parser.add_argument("--arcgis-splits", action="store_true", help="Request optional ArcGIS split-area calculations")
    parser.add_argument("--reference", type=Path, help="Verified permit site-area transcription CSV")
    parser.add_argument("--from-report", type=Path, help="Build from an existing parcel_land_area.csv")
    args = parser.parse_args()
    if (args.input is None) == (args.from_map is None):
        parser.error("Provide an input CSV or --from-map PROJECT.")
    if args.from_map is not None:
        if args.from_report:
            parser.error("--from-map cannot be combined with --from-report.")
        project = args.from_map.strip()
        if not project or project in {".", ".."} or "/" in project or "\\" in project:
            parser.error("--from-map expects a project name without path separators.")
        args.input = args.out_dir / project / f"{project}.csv"
        try:
            capture_parcel_export(args.input)
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            parser.exit(1, f"{error}\n")
    if not args.input.is_file():
        parser.error(f"File does not exist: {args.input}")
    folder = args.out_dir / args.input.stem
    report_path = args.from_report or folder / REPORT_NAME
    status = 0
    if not args.from_report:
        command = [sys.executable, str(PROJECT / "parcel_land_area_pipeline.py"), str(args.input),
                   "--out-dir", str(args.out_dir)]
        for flag in ("reuse_permits", "captcha_in_terminal", "arcgis_splits"):
            if getattr(args, flag):
                command.append("--" + flag.replace("_", "-"))
        if args.reference:
            command.extend(["--reference", str(args.reference)])
        before = report_path.stat().st_mtime_ns if report_path.exists() else None
        status = subprocess.run(command, check=False).returncode
        if status and (not report_path.exists() or report_path.stat().st_mtime_ns == before):
            return status
    destination = folder / WORKBOOK_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
        build_workbook(report_path, destination, args.input)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Saved {destination}", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
