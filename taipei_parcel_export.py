"""Capture the city map's parcel CSV after a user selects parcels in Chrome."""
from pathlib import Path
from tempfile import TemporaryDirectory

from taipei_renewal_designation import RENEWAL_MAP
from taipei_zoning_batch import read_list


def save_parcel_export(page, output):
    """Wait for the report's export button, then save the validated download."""
    export = page.get_by_role("button", name="下載地號清單", exact=True)
    export.wait_for(state="visible", timeout=0)
    with page.expect_download(timeout=30_000) as pending:
        export.click(timeout=30_000)
    with TemporaryDirectory(prefix=".parcel-export-", dir=output.parent) as directory:
        temporary = Path(directory) / "parcel_list.csv"
        pending.value.save_as(temporary)
        read_list(temporary)
        temporary.replace(output)


def capture_parcel_export(output):
    from playwright.sync_api import Error, sync_playwright

    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=False)
            try:
                page = browser.new_page(accept_downloads=True)
                page.bring_to_front()
                page.goto(RENEWAL_MAP, wait_until="domcontentloaded", timeout=60_000)
                print("Select parcels in Chrome and click 都更門檻估算. "
                      "The script will download the parcel list when the report opens.", flush=True)
                save_parcel_export(page, output)
            finally:
                browser.close()
    except Error as error:
        raise RuntimeError(f"Taipei map parcel export did not complete: {error}") from error
    print(f"Saved parcel input CSV to {output}", flush=True)
