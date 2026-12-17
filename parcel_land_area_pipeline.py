"""Build a Taipei parcel land-area report from a parcel CSV."""
import argparse
from pathlib import Path
import subprocess
import sys

PROJECT = Path(__file__).resolve().parent
REPORT_NAME = "parcel_land_area.csv"


def run_stage(label, script, *arguments):
    print(f"\n{label}", flush=True)
    return subprocess.run(
        [sys.executable, str(PROJECT / script), *(str(arg) for arg in arguments)],
        check=False,
    ).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Parcel CSV with 行政區,地段,地號 headers")
    parser.add_argument("--out-dir", type=Path, default=Path("results"), help="Parent folder for the per-input results folders")
    parser.add_argument("--reference", type=Path, help="Optional CSV of verified use-permit area transcriptions")
    parser.add_argument("--captcha-in-terminal", action="store_true", help="Enter the CAPTCHA manually in the terminal without opening a Chrome window")
    parser.add_argument("--reuse-permits", action="store_true",
                        help="Use scans already under this input's official_permits directory")
    parser.add_argument("--arcgis-splits", action="store_true",
                        help="Use ArcGIS to calculate areas for confirmed or possible zoning splits")
    args = parser.parse_args()

    for source in (args.input, args.reference):
        if source is not None and not source.is_file():
            parser.error(f"File does not exist: {source}")

    input_name = args.input.stem
    if input_name in {"", ".", ".."}:
        parser.error("The input filename must provide a results folder name.")
    output = args.out_dir / input_name
    zoning = output / "zoning"
    scans = output / "official_permits"
    report = output / REPORT_NAME
    try:
        zoning_args = [args.input, "--out", zoning]
        if args.arcgis_splits:
            zoning_args.append("--arcgis-splits")
        status = run_stage("1. Look up official zoning and registered parcel areas", "taipei_zoning_batch.py",
                           *zoning_args)
        if status:
            return status

        permits_status = 0
        if not args.reuse_permits:
            permit_args = ["--parcels", args.input, "--with-use", "--out", scans]
            if args.captcha_in_terminal:
                permit_args.append("--captcha-in-terminal")
            permits_status = run_stage("2. Retrieve permit scans",
                                       "construction_permit_search.py", *permit_args)
            if permits_status:
                print("Permit retrieval reported an error. The report will use the scans available on disk.",
                      file=sys.stderr, flush=True)

        report_args = ["--zoning", zoning / "parcel_zoning.csv", "--input", args.input,
                       "--scans", scans, "--out", report]
        if args.reference:
            report_args.extend(["--reference", args.reference])
        status = run_stage("3. Read use permit site areas and floor counts with OCR and write the parcel report",
                           "permit_area_report.py", *report_args)
        return status or permits_status
    except KeyboardInterrupt:
        return 130
    except OSError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
