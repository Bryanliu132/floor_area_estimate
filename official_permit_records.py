"""Retrieve Taipei permit scans after manual CAPTCHA entry in Chrome."""
from contextlib import contextmanager
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from permit_storage import reuse_permit_pages, save_permit_pages

SEARCH_URL = "https://img2.gov.taipei/"
USE_RECORD_LABEL = "使照存根"
CONSTRUCTION_RECORD_LABELS = ("營造執照存根", "建築執照存根")
IMAGE_TYPES = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"II*\x00", "tif"),
    (b"MM\x00*", "tif"),
    (b"%PDF-", "pdf"),
)


def fill_search(page, fields):
    year, kind, district, category, serial = fields
    page.goto(SEARCH_URL, wait_until="domcontentloaded")
    page.locator("#iSearchMethod").select_option("03", timeout=30000)
    page.locator("#iDocType").select_option(label=kind or "建")
    if district:
        page.locator("#iArea").select_option(label=district, timeout=10000)
    if category:
        page.locator("#iOffice").select_option(label=category, timeout=10000)
    # The site's search-mode initialization resets the form before populating its menus.
    year_field = page.locator("#iDocYear")
    serial_field = page.locator("#iDocSerialNo")
    year_field.fill(year)
    serial_field.fill(serial)
    page.locator("#iCaptcha").focus()
    if (year_field.input_value(), serial_field.input_value()) != (year, serial):
        raise ValueError(f"Official search did not retain permit year {year} and number {serial}.")


def record_response(response, function):
    if response.url != SEARCH_URL + "Handler/F100Hdlr.ashx" or response.request.method != "POST":
        return False
    payload = response.request.post_data_json
    return isinstance(payload, dict) and payload.get("FunctionId") == function


def record_rows(response):
    if not response.ok:
        raise ValueError(f"Official records request returned HTTP {response.status}.")
    data = response.json()
    if data.get("ResultCode") != "1":
        raise ValueError("The official records search could not load the record.")
    return data.get("ObjParams", {}).get("P_RTN_REFCUR") or []


@contextmanager
def captcha_screenshot(page):
    page.wait_for_function("""() => {
        const image = document.querySelector('#iImgCaptcha');
        return image?.complete && image.naturalWidth > 0;
    }""", timeout=30000)
    with TemporaryDirectory(prefix="taipei-permit-captcha-") as directory:
        screenshot = Path(directory) / "captcha.jpg"
        page.locator("#iImgCaptcha").screenshot(path=screenshot, type="jpeg")
        yield screenshot


def wait_for_captcha_entry(page, permit):
    with captcha_screenshot(page) as screenshot:
        print(f"\n{permit}: CAPTCHA screenshot: {screenshot}", flush=True)
        print("Enter the four digits manually in Chrome and click 查詢.", flush=True)
        page.wait_for_function("""() =>
            /[0-9]{4}/.test(document.querySelector('#iCaptcha')?.value ?? '')
            || location.pathname.toLowerCase().endsWith('/f100/f101.aspx')
        """, timeout=300000)


def submit_terminal_captcha(page, permit, fields):
    while True:
        with captcha_screenshot(page) as screenshot:
            print(f"\n{permit}: Open this CAPTCHA screenshot: {screenshot}", flush=True)
            code = input("Type the four digits, or press Enter to skip: ").strip()
            while code and not re.fullmatch(r"[0-9]{4}", code):
                code = input("Enter exactly four digits, including any leading zero: ").strip()
        if not code:
            return False

        page.locator("#iCaptcha").fill(code)
        page.locator("#btnSearch").click()
        result = page.wait_for_function("""() => {
            if (location.pathname.toLowerCase().endsWith('/f100/f101.aspx')) return 'accepted';
            const messages = [...document.querySelectorAll('.jconfirm-title')];
            if (messages.some(message => message.textContent.includes('驗證碼輸入錯誤'))) return 'rejected';
            return false;
        }""", timeout=30000)
        if result.json_value() == "accepted":
            return True
        print("The site rejected that code. Loading a fresh CAPTCHA.", flush=True)
        fill_search(page, fields)


def choose_terminal_record(choices, permit):
    print(f"{permit}: Multiple records matched. Choose a row, or press Enter to skip.", flush=True)
    details = choices.locator(".wsBtnDetail")
    details.first.wait_for()
    for index, label in enumerate(choices.all_inner_texts(), 1):
        print(f"  {index}. {' '.join(label.split())}", flush=True)
    count = details.count()
    while selection := input("Record number: ").strip():
        if selection.isascii() and selection.isdecimal() and 1 <= int(selection) <= count:
            return details.nth(int(selection) - 1)
        print(f"Enter a record number from 1 to {count}.", flush=True)
    return None


def collect_scans(context, permit, fields, destinations, *, captcha_in_terminal=False):
    page = context.new_page()
    try:
        fill_search(page, fields)
        search_responses = []

        def save_search_response(response):
            if record_response(response, "F101F03"):
                search_responses.append(response)

        page.on("response", save_search_response)
        if captcha_in_terminal:
            if not submit_terminal_captcha(page, permit, fields):
                return False
        else:
            wait_for_captcha_entry(page, permit)
        page.wait_for_url("**/F100/F101.aspx", timeout=300000)
        if not search_responses:
            page.wait_for_event("response", predicate=lambda response: record_response(response, "F101F03"),
                                timeout=30000)
        records = record_rows(search_responses[-1])
        page.remove_listener("response", save_search_response)
        if not records:
            print(f"{permit}: The official search returned no records.", file=sys.stderr)
            return False

        rows = page.locator("#dataTables tbody tr")
        details = rows.locator(".wsBtnDetail")
        labels = (USE_RECORD_LABEL,) if fields[1] == "使" else CONSTRUCTION_RECORD_LABELS
        matching_count = sum((record.get("Col03_1") or "").strip() in labels for record in records)
        if not matching_count:
            print(f"{permit}: No result labeled {' or '.join(labels)}.", file=sys.stderr)
            return False
        label_pattern = re.compile(r"^\s*(?:" + "|".join(map(re.escape, labels)) + r")\s*$")
        choices = rows.filter(has=page.get_by_role("cell", name=label_pattern))
        if matching_count == 1 or captcha_in_terminal:
            details.first.wait_for()
            if choices.count() < matching_count:
                # The matching records can be on another table page.
                page.evaluate("jQuery('#dataTables').DataTable().page.len(-1).draw()")

        selected_detail = None
        if captcha_in_terminal and matching_count > 1:
            selected_detail = choose_terminal_record(choices, permit)
            if selected_detail is None:
                return False

        with page.expect_response(lambda response: record_response(response, "F102F01"), timeout=300000) as detail:
            if selected_detail is not None:
                selected_detail.click()
            elif matching_count == 1:
                print(f"{permit}: Opening the matching permit stub.", flush=True)
                choices.locator(".wsBtnDetail").click()
            else:
                print(f"{permit}: {matching_count} matching permit stubs. Open the desired record in Chrome.", flush=True)
                page.wait_for_url("**/F100/F102.aspx", timeout=300000)
        return save_record_scans(detail.value, page, context, permit, destinations)
    finally:
        page.close()


def save_record_scans(response, page, context, permit, destinations):
    pages = record_rows(response)
    image_paths = list(dict.fromkeys(row["FilePath"] for row in pages if row.get("FilePath")))
    if not image_paths:
        print(f"{permit}: The official record contains no scan pages.", file=sys.stderr)
        return False

    scans = []
    for index, path in enumerate(image_paths, 1):
        print(f"{permit}: Downloading official scan page {index}/{len(image_paths)}.", flush=True)
        # The viewer supplies the encoded path for each page in the selected record.
        response = context.request.get(SEARCH_URL + "Handler/ImgHdlr.ashx?img=" + path,
                                       headers={"Referer": page.url}, timeout=30000)
        try:
            if not response.ok:
                raise ValueError(f"Permit scan request returned HTTP {response.status}.")
            image = response.body()
            extension = next((ext for signature, ext in IMAGE_TYPES if image.startswith(signature)), None)
            if extension is None:
                raise ValueError("The official viewer returned an unrecognized scan format.")
            scans.append((extension, image))
        finally:
            response.dispose()

    save_permit_pages(permit, scans, destinations)
    return True


def search_records(jobs, *, captcha_in_terminal=False):
    pending = []
    failures = False
    for permit, fields, destinations in jobs:
        try:
            if not reuse_permit_pages(permit, destinations):
                pending.append((permit, fields, destinations))
        except (OSError, ValueError) as error:
            print(f"{permit}: {error}", file=sys.stderr)
            failures = True
    if not pending:
        return not failures

    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=captcha_in_terminal)
        except Error as error:
            raise RuntimeError(f"Could not launch Chrome for official permit search: {error}") from error
        context = browser.new_context()
        for index, (permit, fields, destinations) in enumerate(pending, 1):
            print(f"Official records search [{index}/{len(pending)}] for {permit}", flush=True)
            try:
                if not collect_scans(context, permit, fields, destinations, captcha_in_terminal=captcha_in_terminal):
                    failures = True
            except (Error, OSError, ValueError) as error:
                print(f"{permit}: {error}", file=sys.stderr)
                failures = True
    return not failures
