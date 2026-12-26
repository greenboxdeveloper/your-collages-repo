#!/usr/bin/env python3
"""Write app/content_state.json, the small file that tells the app (3.2.7+) which content lists are new.

One mark per list: the first 16 hex characters of the SHA-256 of the list file, exactly as it is served.
The app compares a mark with the hash of the list it has loaded and loads the list again when they differ,
so an old copy from a cache corrects itself at the next check. There is no date in the file on purpose:
a mark may only change when its list changed. The Home list is not here, its version goes up on every run.

Written by hand in scripts/content_state_source.json:
    "settings"   any text; the app fetches its Firebase settings again when it changes
    "versions"   another file for a list, for exact app versions only (instead of an address like /u):
                 {"3.2.7": {"templates": "Templates/templates_index_unlocked.json"}}
A mistake there stops the run before the upload, so the content that is live stays as it is.

Runs after all other generators. The address /u of app 3.2.5 has another template list, these marks don't fit there.
    python3 scripts/generate_content_state.py
    python3 -m unittest discover -s scripts -p "test_*.py"
"""

import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
SOURCE = "scripts/content_state_source.json"
OUTPUT = "app/content_state.json"
FORMAT = 1
FIRST_VERSION = (3, 2, 7)  # older apps never read the file

# Names the app knows: never rename or remove one. A new one is fine, the app ignores unknown names.
LISTS = {
    "templates": "Templates/templates_index.json",
    "carousels": "Templates/carousel_index.json",
    "stickers": "Stickers/sticker_store_manifest.json",
    "backgrounds": "Backgrounds/background_store_manifest.json",
    "frames": "Frames/frame_manifest.json",
    "polaroid_frames": "PolaroidFrame/polaroid_frame_manifest.json",
    "shapes": "Shapes/shape_store_manifest.json",
    "fonts": "Fonts/font_catalog.json",
    "filters": "Filters/filter_manifest.json",
    "png_templates": "PNGTemplates/png_template_manifest.json",
    "layouts": "enhanced_manifest.json",
}


class Problem(Exception):
    pass


def _load(root: Path, path: str) -> tuple[bytes, dict]:
    try:
        data = (root / path).read_bytes()
        doc = json.loads(data)
    except (OSError, ValueError) as error:
        raise Problem(f"{path} can't be read: {error}") from None
    if not isinstance(doc, dict):
        raise Problem(f"{path} is not a JSON object")
    return data, doc


def _entry(root: Path, path: str) -> dict:
    return {"path": path, "mark": hashlib.sha256(_load(root, path)[0]).hexdigest()[:16]}


def _list_fields(doc: dict) -> set[str]:
    return {key for key, value in doc.items() if isinstance(value, list)}


def _version_lists(root: Path, version: str, paths) -> dict:
    where = f'{SOURCE}, version "{version}"'
    if not re.fullmatch(r"\d+(\.\d+){1,2}", version):
        raise Problem(f"{where}: not a version number")
    if tuple(map(int, version.split("."))) < FIRST_VERSION:
        raise Problem(f"{where}: only {'.'.join(map(str, FIRST_VERSION))} and later read this file")
    if not isinstance(paths, dict) or not paths:
        raise Problem(f"{where}: needs at least one list")
    lists = {}
    for name, path in paths.items():
        if name not in LISTS:
            raise Problem(f'{where}: unknown list "{name}", known: {", ".join(LISTS)}')
        parts = PurePosixPath(path).parts if isinstance(path, str) else ()
        if not parts or parts[0] in ("/", "scripts") or any(part.startswith(".") for part in parts):
            raise Problem(f'{where}: "{path}" is not a file the server has')
        if _list_fields(_load(root, path)[1]) != _list_fields(_load(root, LISTS[name])[1]):
            raise Problem(f'{where}: "{path}" is not a list of {name}')
        lists[name] = _entry(root, path)
    return lists


def content_state(root: Path) -> dict:
    source = _load(root, SOURCE)[1]
    if unknown := set(source) - {"settings", "versions"}:
        raise Problem(f"{SOURCE}: unknown field {', '.join(sorted(unknown))}")
    settings, versions = source.get("settings", ""), source.get("versions", {})
    if not isinstance(settings, str) or not isinstance(versions, dict):
        raise Problem(f'{SOURCE}: "settings" must be a text and "versions" an object')

    state = {"format": FORMAT, "lists": {name: _entry(root, path) for name, path in LISTS.items()}}
    if settings:
        state["settings"] = settings
    if versions:
        state["versions"] = {version: _version_lists(root, version, paths) for version, paths in sorted(versions.items())}
    return state


def main(root: Path = ROOT) -> int:
    try:
        state = content_state(root)
    except Problem as problem:
        print(f"::error::[content-state] {problem}", file=sys.stderr)
        return 1
    output = root / OUTPUT
    text = json.dumps(state, indent=2, ensure_ascii=False) + "\n"
    changed = not output.exists() or output.read_text(encoding="utf-8") != text
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(f"[content-state] {len(state['lists'])} lists, {len(state.get('versions', {}))} app versions with own lists → {OUTPUT}"
          + ("" if changed else " (unchanged)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
