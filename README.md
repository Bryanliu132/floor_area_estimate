# floor_area_estimate

Project files for floor area estimation.

## Build the floor area bonus workbook

```sh
.venv/bin/python floor_area_bonus_pipeline.py test_files/lianyun.csv --reuse-permits
```

This runs the parcel pipeline and writes `results/lianyun/floor_area_bonus_estimate.xlsx`. Open the workbook in Excel or Numbers, or import it into Google Sheets. Drop `--reuse-permits` to retrieve permit scans during the run. Use `--from-report results/lianyun/parcel_land_area.csv` to build the workbook offline from an existing report for the same parcels. Parcel report generation records the Taipei 115 renewal designation and overlap. Regenerate an older report to populate that data. Each run generates a fresh workbook. Save a separate copy after entering project inputs you want to keep.

- **Bonus Review** imports parcel, zoning, cadastral and use-permit data. Standard zones get the chart FAR. Conditional designations use the original zoning stated in parentheses. Road-boundary cases can use the stated zone provisionally. Review the FAR basis column and use the yellow override for verified site-specific or weighted split FAR. Enter permit dates, stories, original FAR and confirmed bonus eligibility in the yellow cells.
- **Permit Sites** lists each shared use-permit area once. Bonus Review previews its allocation in proportion to the listed cadastral areas. Confirm its full site area and cadastral denominator before calculating the permit base proxy. The project team must verify the lawful original building floor area separately.
To start from the [Taipei urban renewal map](https://cloud.land.gov.taipei/urland/urban.html), run:

```bash
.venv/bin/python floor_area_bonus_pipeline.py --from-map my_project
```

In Chrome, select the parcels and click **都更門檻估算**. When the report opens, the script clicks **下載地號清單**, saves the parcel CSV as `results/my_project/my_project.csv`, and continues through the normal workbook pipeline. This mode uses Chrome and Playwright.

- **Bonus Application** calculates requests and totals from the confirmed inputs. Enter the architect-certified pedestrian bonus floor area in **F16**, and enter the transfer of development rights percentage in **E22**. Combined amounts update as each bonus input is entered and show a running estimate until the inputs are complete. Building age and Article 14 timing use today’s date. The disaster prevention rate is calculated per parcel as 30% times allocated use-permit area divided by cadastral area. A verified zero marks an inapplicable item.
- **Inputs and Sources** and **Zone Rates** show where the figures come from and what still needs confirmation.

## Build the parcel land-area report

From the project root on macOS, set up Python dependencies. The full workflow uses Google Chrome and Xcode Command Line Tools.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-ocr.txt playwright
```

Run the pipeline with a parcel CSV containing `行政區,地段,地號`:

```sh
.venv/bin/python parcel_land_area_pipeline.py test_files/lianyun.csv
```

The pipeline calculates zoning, retrieves construction and use permits, then runs OCR on the use-permit site areas. When prompted, read the CAPTCHA in Chrome or open the temporary JPEG path printed in the terminal. Type the four digits in Chrome and click **查詢**. The temporary JPEG is deleted as soon as four digits are entered. For use permits, the search selects records labeled exactly **使照存根**.

Add `--captcha-in-terminal` to the pipeline, construction search, or use-permit search to run Chrome in the background. Open the JPEG path printed in the terminal, then type the code at the prompt. The script submits the code through the official form and deletes the JPEG. If several records match, it asks you to select a row in the terminal.

Each input CSV gets a folder named after the file without its extension. For example, `test_files/lianyun.csv` writes to `results/lianyun/`.

| Path under `results/lianyun/` | Contents |
| --- | --- |
| `parcel_land_area.csv` | Parcel number, zoning, recorded cadastral area, mapped area, use-permit site area, and OCR status |
| `zoning/parcel_zoning.csv` | Per-parcel zoning and area breakdown |
| `zoning/zone_totals.csv` | Combined totals by zone |
| `official_permits/<parcel>/construction/` | Construction scan pages |
| `official_permits/<parcel>/use/` | Use-permit scan pages |

Use `--out-dir` to choose the parent directory. The pipeline still creates a subfolder for the CSV. Use `--reuse-permits` to run zoning and OCR against scans already in that CSV's folder. CSVs with the same filename use the same subfolder, so give separate runs distinct filenames or parent directories. The pipeline uses OCR by default. Pass `--reference` only if you want to supply independently verified transcriptions. A zoning failure stops the pipeline. If permit retrieval fails, the pipeline writes the report from the available scans and exits with a failure status. Check the report's `area_source` column for missing or uncertain values.

By default the pipeline uses NLSC for section codes, registered parcel areas and permit-map locations, and Taipei's official zoning search for zoning descriptions. Add `--arcgis-splits` to calculate mapped areas for parcels with an official split or a possible boundary split. Split and conditional parcels retain their official descriptions and registered areas when a mapped breakdown is unavailable.

The entry point coordinates the existing commands. `taipei_zoning_batch.py` handles zoning, `construction_permit_search.py` and `use_permit_search.py` handle permits, and `permit_area_report.py` handles OCR and the final join. The individual commands below can be used to retry a stage.

## Sites used to generate the parcel land-area CSV

| Source | What the pipeline uses |
| --- | --- |
| [NLSC land-information map](https://maps.nlsc.gov.tw/T09/mapshow.action) | Supplies the registered area and the verified parcel point and bounds used for permit lookup and map OCR. |
| [Taipei ArcGIS cadastral layers](https://uptilev.gov.taipei/arcgis/rest/services/Urban/Land/MapServer) | Supplies parcel boundaries for split-parcel calculations when `--arcgis-splits` is enabled. |
| [Taipei ArcGIS land-use zoning layer](https://uptilev.gov.taipei/arcgis/rest/services/UrbanPlan2/UP2/MapServer/2) | Supplies zoning polygons for split-parcel calculations when `--arcgis-splits` is enabled. |
| [Taipei official parcel zoning search（使用分區查詢）](https://zone.udd.gov.taipei/ZoneSearch.aspx) | Supplies the official zoning description for each parcel and any caveats, such as a possible road-land boundary. |
| [Taipei UDD permit map](https://bim.udd.gov.taipei/UDDPlanMap/?recode=1) | The UDD map supplies cadastral polygons and construction permit label coordinates. |
| [Taipei construction permit viewer](https://bmenew.gov.taipei/e/BudViewer.aspx) | Tries the map-linked route to retrieve construction permit scans. The viewer opens the city's image-record system when a record is available. |
| [Taipei official permit records search（建築執照存根查詢）](https://img2.gov.taipei/) | Retrieves use-permit scans and serves as the fallback for construction permits. This search uses manual CAPTCHA entry when required. |

Apple Vision reads permit numbers and site areas locally from the saved images. The cadastral-area columns use the NLSC registered value. If an optional ArcGIS split calculation yields a mapped parcel area and the NLSC area is unavailable, the report labels the fallback `arcgis_mapped_fallback`. The mapped area has separate columns.

## Run the Taipei zoning batch

In VS Code, open the Command Palette, choose **Tasks: Run Task**, then select **Run Taipei zoning batch**. Enter the path to your parcel CSV. The path can be absolute or relative to this project. The CSV must include the columns `行政區,地段,地號`.

If you have the VS Code Python and Python Debugger extensions, you can also select **Run Taipei zoning batch** in Run and Debug and press F5.

The batch writes `parcel_zoning.csv` and `zone_totals.csv`. For a parcel with one unqualified official designation, the batch assigns its full registered area to that zone. The per-parcel CSV links to the official search in row 1, with headers in row 2. The `area_basis` column distinguishes registered and mapped figures, and zone totals are grouped by that basis. Parcels without an area allocation are excluded from zone totals. Pass `--arcgis-splits` to the batch or pipeline to request mapped split calculations.

To set up the environment again on macOS and run from the terminal:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python taipei_zoning_batch.py input.csv --out results
```

## Test with the Lianyun parcel list

Run `.venv/bin/python test/test_lianyun.py` from the project root. The test uses live NLSC and Taipei zoning lookups, checks that each input parcel appears in the results, and compares the parcel and zoning area totals. After the checks pass, it saves both CSVs in `test/`.

Run `.venv/bin/python -m unittest discover -s test -p test_parcel_reference.py -v` to check all five columns in the Huaisheng and Lianyun reference CSVs. The tests use live NLSC and UDD lookups and saved scans for OCR.

## Test use-permit OCR on the saved construction scans

On macOS, with the OCR requirements installed, run:

```sh
.venv/bin/python test/test_use_permit_ocr.py
```

The fixtures in `test_files/construction_ocr/` are copies of the saved Lianyun construction permit pages. They cover the five distinct construction records shared by the ten parcels. The test checks the exact use-permit ID recovered from each document and fails if OCR returns a conflicting ID from any page. It runs locally without the map, manual ID overrides, or permit downloads.

## Test site-area OCR on saved use permits

```sh
.venv/bin/python test/test_permit_area_ocr.py
```

This test reads five use-permit images locally and checks the exact square-meter components without loading a reference CSV. It covers single values, four decimal places, split **騎樓** and **其他** rows, and a slash in the **騎樓** field. The linked scans are under `test_files/use_permit_area_ocr/` and the separate `1116` sample is in `test_files/`. A sixth scan, for parcel 260, verifies that OCR reads `299.772 m²` and the report writes it without a reference CSV.

## Download construction permit scans

`construction_permit_download.py` provides the parcel lookup and direct-viewer download functions used by `construction_permit_search.py`. You can also run it directly. These scripts cover construction permits (建照 and legacy 營照). Use permits (使照) are a separate record type.

Run either command in the VS Code terminal from the project root:

```sh
.venv/bin/python construction_permit_download.py --permit '055..大安.新.0019'
.venv/bin/python construction_permit_download.py --parcels test_files/lianyun.csv --out results/permits
```

The parcel command queries an interior point per parcel, prints the permit numbers returned by the map, and downloads each distinct public permit stub once. A point lookup can miss records elsewhere on the parcel. Missing map matches are printed, and failed downloads, including incomplete permit numbers, are reported while the batch continues. The command exits with status 1 if any lookup or download fails.

Scans are saved as `<permit>-page-<number>.<extension>` under `results/permits/` by default. Both commands create a parcel folder such as `中正區-臨沂段-三小段-259` for parcel inputs. For construction and use permits, the commands reuse saved scans with the same full permit ID anywhere under the same output folder, including on a later run. The pages are copied into each matching parcel folder. The viewer and CAPTCHA are only needed for missing permits. When the input gives only a permit number or a screenshot, the folder uses the permit number. Construction scans go into a `construction/` subfolder. Existing files at the same path are kept. Use `--out` to choose a different folder.

## Find and download construction permit scans

Pass one parcel with `--parcel` or a CSV with the headers `行政區,地段,地號` with `--parcels`. The script first looks for complete permit labels inside the UDD cadastral boundary. If it finds none, it checks UDD building sites that cover at least 95% of the parcel and accepts a permit only when those sites identify a single permit. The shared-site match uses map geometry. The original permit may list historical lot numbers.

You can also supply an existing zoomed screenshot with `--image` or known permit numbers with `--permit` or `--csv`. Keep both lines in screenshots where the year and serial appear separately.

```sh
.venv/bin/python construction_permit_search.py --parcels test_files/lianyun.csv
.venv/bin/python construction_permit_search.py --parcel 中正區 臨沂段 三小段 260
.venv/bin/python construction_permit_search.py --image "/path/to/zoomed map screenshot.png"
.venv/bin/python construction_permit_search.py --permit '055..大安.新.0019'
.venv/bin/python construction_permit_search.py --csv permits.csv --out test_files
```

Use a UTF-8 CSV with a `permit_number` or `執照號碼` header and one map permit number per row. The script tries the direct viewer for each distinct permit and opens the official search for any failures. Automatic map capture and the fallback require Google Chrome and Playwright (`.venv/bin/python -m pip install playwright`). Enter the CAPTCHA in Chrome and click **查詢**. The script opens a single matching record and saves all its scan pages. If several records match, open the desired one in Chrome and the script saves its pages. The default output folder is `results/official_permits/`.

## Read construction permit numbers from map screenshots

Zoom into the Taipei map and crop the screenshot around one permit label. Keep both lines if the year and serial appear separately. Run this command from the VS Code terminal on macOS with Xcode Command Line Tools installed:

```sh
.venv/bin/python construction_permit_ocr.py "/path/to/map screenshot.png"
```

The command uses Apple's local Vision framework. It tries several rotations and prints complete permit candidates, one per line. Use `--show-text` to inspect the recognized text. Check the candidate against the map before using it to look up a record.

For parcel 260, the screenshot's `54.營.` and `1435` resolve to `054.營...1435`.


## Download both permit types for a parcel

```sh
.venv/bin/python construction_permit_search.py --parcel 中正區 臨沂段 三小段 259 --with-use
```

Use `--parcels test_files/lianyun.csv --with-use` for a batch. The command fetches the construction scans, reads them for a use-permit reference, and opens the official use-permit search when it finds one. Enter the CAPTCHA and click **查詢** when prompted. The command saves the records under the parcel's `construction/` and `use/` folders. If OCR cannot recover a use-permit number, the batch reports the missing match.

## Read and download use permits

Pass a downloaded construction scan or a directory of construction scans:

```sh
.venv/bin/python use_permit_search.py --scans 'test_files/055..大安.新.0019-page-1.jpg' --ocr-only
.venv/bin/python use_permit_search.py --scans results/lianyun/official_permits
```

The script reads references such as `55使字第0983號` from JPG, PNG, or TIFF scans using Apple Vision. If the first pass finds no reference, it isolates the year and serial, varies each field’s crop and contrast, and retries top-of-page stamps in isolated header bands. An inferred year earlier than the construction permit is treated as unresolved. Conflicting readings go to the next page for another attempt. For inline stamps, it also removes horizontal rules that cross the serial number. It opens the official search with permit type **使**, the year, and the serial filled in. Enter the CAPTCHA and click **查詢**. The script selects the result labeled exactly **使照存根** and skips labels with parenthesized qualifiers. If multiple rows have that exact label, choose the desired **使照存根** row in Chrome. If none match, the script reports that and skips the permit. The script saves the scans under `<parcel or construction permit ID>/use/`, next to `construction/` for new downloads. Use `--out` to choose a different parent folder. Pages with no complete use-permit reference are reported. With `--ocr-only`, the command reports the matching ID without opening the official search. For faded handwritten years like parcel 260’s, install `requirements-ocr.txt` to enable focused OCR on faded stamp years and separately stamped serial numbers. If OCR still cannot recover the number, pass a verified ID with `--permit` and supply scans for a single parcel. For example, the stamp on parcel 260’s construction scan reads `55使字第0228號`, so use `--permit 055.使...0228`.

## Report cadastral and use-permit areas

On macOS, install the Python OCR dependencies and run:

```sh
.venv/bin/python -m pip install -r requirements-ocr.txt
.venv/bin/python permit_area_report.py \
  --zoning test/parcel_zoning.csv \
  --scans results/lianyun/official_permits \
  --reference test_files/use_permit_area_reference.csv \
  --out results/lianyun/parcel_land_area.csv
```

The report reads the NLSC registered area, mapped area, and zoning from the zoning CSV. For older zoning CSVs without an NLSC value, it uses the mapped area and labels the fallback. ArcGIS boundary geometry is used for zoning intersections when `--arcgis-splits` is enabled. The permit area is the **基地面積** on the scan, with **騎樓** and **其他** added when the form splits them. A slash through the **騎樓** value counts as zero. An unreadable field is flagged for review. Both areas are reported in square meters and 坪. A permit that covers multiple parcels retains its whole site area on each linked row. Use the permit ID to deduplicate those totals.

For parcels without permit evidence, the pipeline checks the parcel center using the [NLSC land-use survey API](https://data.gov.tw/en/datasets/168062). An open-land classification and an empty Taipei construction-permit map result can prefill a provisional building exclusion in Bonus Review. Check the source and survey date in the parcel CSV before relying on the estimate. Clear the exclusion if building presence is uncertain.

The report also reads floor counts from the use permit. It records above-ground floors, separately labeled basement floors, the OCR text and status, and the source scan path. OCR processes crops in memory. Parcels linked to the same permit share its reading. Blank counts with `needs_review` require manual verification.

An optional reference CSV can supply independently transcribed area components for matching scanned permits. The report identifies whether OCR matched the entire reference, matched its numeric component with another field unread, or required the transcription. Uncertain OCR and missing permits have blank permit areas. The report includes only parcels in the zoning CSV.
