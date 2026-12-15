"""Shared filesystem layout and reuse of saved permit scans."""
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

IMAGE_TYPES = {
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "tif": (b"II*\x00", b"MM\x00*"),
    "tiff": (b"II*\x00", b"MM\x00*"),
    "pdf": (b"%PDF-",),
}


def parcel_directory(key):
    district, section, subsection, lot = key
    main, _, sub = lot.partition("-")
    lot_number = str(int(main))
    if sub and int(sub):
        lot_number += f"-{int(sub)}"
    parts = (district, section, subsection) if subsection != "-" else (district, section)
    # Escape path separators and delimiters while keeping Chinese names readable.
    escapes = str.maketrans({"%": "%25", "/": "%2F", chr(92): "%5C", "-": "%2D"})
    escaped = [part.translate(escapes) for part in parts]
    return "-".join([*escaped, lot_number])


def permit_destinations(output, permit, parcels=()):
    identities = sorted({parcel_directory(key) for key in parcels}) or [permit]
    return [output / identity / "construction" for identity in identities]


def page_inventory(directory, permit):
    pattern = re.compile(rf"{re.escape(permit)}-page-([1-9][0-9]*)\.([A-Za-z]+)")
    pages = {}
    for path in directory.glob(f"{permit}-page-*"):
        match = pattern.fullmatch(path.name)
        if not match or match[2] not in IMAGE_TYPES or not path.is_file():
            continue
        number = int(match[1])
        if number in pages:
            return []
        pages[number] = path
    if not pages or sorted(pages) != list(range(1, len(pages) + 1)):
        return []
    ordered = [pages[number] for number in sorted(pages)]
    manifest = directory / f".{permit}.pages.json"
    if manifest.is_file():
        try:
            if json.loads(manifest.read_text()) != [path.name for path in ordered]:
                return []
        except ValueError:
            return []
    return ordered


def valid_saved_page(extension, data):
    return data.startswith(IMAGE_TYPES[extension]) and (
        extension not in {"jpg", "jpeg"} or data.endswith(b"\xff\xd9")
    )


def read_saved_pages(paths):
    images = []
    for path in paths:
        extension = path.suffix[1:]
        data = path.read_bytes()
        if not valid_saved_page(extension, data):
            return []
        images.append((extension, data))
    return images


def reuse_permit_pages(permit, destinations):
    destinations = tuple(destinations)
    candidates = set(destinations)
    for directory in destinations:
        root = directory.parent.parent
        candidates.add(root)  # Older downloads used a flat output folder.
        candidates.update(root.glob(f"*/{directory.name}"))
    inventories = [page_inventory(directory, permit) for directory in sorted(candidates)]
    for paths in sorted(inventories, key=len, reverse=True):
        images = read_saved_pages(paths)
        if images:
            print(f"{permit}: Reusing {len(images)} saved page(s) from {paths[0].parent}.", flush=True)
            save_permit_pages(permit, images, destinations)
            return True
    return False


def write_new_file(path, contents):
    # Publish a complete file without overwriting a scan another process has saved.
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        file.write(contents)
    try:
        path.hardlink_to(temporary)
        return True
    except FileExistsError:
        return False
    finally:
        temporary.unlink()


def save_permit_pages(permit, images, destinations):
    names = [f"{permit}-page-{index}.{extension}"
             for index, (extension, _) in enumerate(images, 1)]
    for directory in destinations:
        directory.mkdir(parents=True, exist_ok=True)
        # The inventory records the full page count even when a run is interrupted.
        manifest = directory / f".{permit}.pages.json"
        inventory = json.dumps(names).encode()
        if not write_new_file(manifest, inventory) and manifest.read_bytes() != inventory:
            raise ValueError(f"Saved page list differs for {permit} in {directory}.")
        for name, (extension, image) in zip(names, images):
            path = directory / name
            if write_new_file(path, image):
                print(path, flush=True)
            elif valid_saved_page(extension, path.read_bytes()):
                print(f"{path} (already exists)", flush=True)
            else:
                raise ValueError(f"Existing scan is incomplete or invalid: {path}")
