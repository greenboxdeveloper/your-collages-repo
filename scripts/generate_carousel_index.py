#!/usr/bin/env python3
"""Generate ``Templates/carousel_index.json``, the app's catalog of carousel templates (3.2.5+).

Carousels sit in the same event folders as the regular templates but have their own index, because app
versions before 3.2.5 can't show slides and can't skip an entry they don't understand. They only read
``templates_index.json``, so nothing listed here reaches them.

    Templates/<Event>/<Name>.json         recipe, from the app's template exporter
                      <Name>.jpg          cover: slide 1 plus the first half of slide 2
                      <Name>_s1.jpg …     one image per slide

``_F`` at the end of the recipe name makes the template free (``Name_F.json``; the images can keep
their names), otherwise it is Pro. ``Templates/store_order.json`` sets the order of both kinds.

App 3.2.5 keeps a recipe it has downloaded for good; only a new file name makes it download again (3.2.7
compares with the server by itself). So a corrected recipe goes live twice with the same content: as
``Name.json``, for phones that still have the older list, and as ``Name.r2.json`` (next time ``.r3``). The index
names the newest copy, and ``Name.json`` when that copy is not the same.

A template with a problem is left out of the index and reported, and the rest are published, so one
bad export never holds back other content.

    python3 scripts/generate_carousel_index.py --check    # report problems, write nothing, exit 1 if any
    python3 scripts/generate_carousel_index.py            # write the index
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from PIL import Image

from generate_enhanced_manifest import (
    RECIPE_REVISION,
    _JSON_TEMPLATE_PREVIEW_EXTS,
    _TEMPLATE_STORE_ORDER_FILE,
    _apply_template_store_order,
    _attach_search_tags,
    _clean_stem_premium_suffix,
    _collect_regular_templates,
    _folder_display_base_and_premium_default,
    _slide_images,
    _slugify,
    _split_template_recipes,
    _store_stem_to_name_and_premium,
    _template_key,
    _template_packs,
    _title_from_stem,
    _write_versioned_manifest,
)

REPO = Path(__file__).resolve().parents[1]
INDEX_NAME = "carousel_index.json"

# These mirror the app: TemplateStoreCatalog.IndexPayload.Entry.carousel, CarouselSlideGate and
# TemplateSandboxPreviewRenderer.carouselPreviewViewports.
MIN_APP = "3.2.5"
MIN_SLIDES, MAX_SLIDES = 2, 20
FREE_SLIDES = 10
COVER_SLIDES = 1.5

ASPECT_TOLERANCE = 0.01
RECOMMENDED_LONG_SIDE = 1080
HEAVY_IMAGE_BYTES = 600_000


class Problem(Exception):
    """Why a template can't be published."""


class Report:
    """Prints problems and notes; on GitHub they also show on the run's summary page."""

    def __init__(self) -> None:
        self.problems = 0

    def problem(self, path: Path, text: str) -> None:
        self.problems += 1
        self._print("error", path, f"not published: {text}")

    def note(self, path: Path, text: str) -> None:
        self._print("warning", path, text)

    @staticmethod
    def _print(level: str, path: Path, text: str) -> None:
        name = f"{path.parent.name}/{path.name}"
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::{level} title=Carousel template::{name}: {text}")
        else:
            print(f"[carousel-index] {level}: {name}: {text}", file=sys.stderr)


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _cover_images(pack: Path) -> dict[str, Path]:
    """Images with the plain name of a template, by template key."""
    images = [p for p in pack.iterdir() if p.is_file() and p.suffix.lower() in _JSON_TEMPLATE_PREVIEW_EXTS]
    # Two files for the same image: the better-ranked extension wins, as in the regular index.
    images.sort(key=lambda p: (_JSON_TEMPLATE_PREVIEW_EXTS.index(p.suffix.lower()), p.name.lower()))
    covers: dict[str, Path] = {}
    for path in images:
        covers.setdefault(_template_key(path.stem), path)
    return covers


def _read_canvas(path: Path, is_premium: bool) -> tuple[int, int, int]:
    """(slides, slide width, slide height) as the editor will open them."""
    try:
        recipe = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise Problem(f"the recipe is not valid JSON ({error})") from None
    parts = [recipe.get(k) for k in ("layout", "editor", "chrome")] if isinstance(recipe, dict) else []
    if not parts or not all(isinstance(p, dict) for p in parts):
        raise Problem("this is not a template recipe exported from the app")
    layout, _, chrome = parts

    slides = chrome.get("canvas_carousel_slides")
    if not _is_count(slides) or slides < MIN_SLIDES:
        raise Problem("there are slide images for it, but the recipe has no slides (export the template again)")
    if slides > MAX_SLIDES:
        raise Problem(f"{slides} slides, the app shows at most {MAX_SLIDES}")
    if chrome.get("canvas_ratio_preset"):
        raise Problem("canvas_ratio_preset is set, so the app would open one picture without slides")
    width, height = chrome.get("canvas_custom_width"), chrome.get("canvas_custom_height")
    if not _is_count(width) or not _is_count(height):
        raise Problem("the canvas size is missing")
    if width % slides:
        raise Problem(f"canvas width {width} does not divide evenly into {slides} slides")

    if not is_premium:
        if layout.get("isPremium") is True:
            raise Problem("the name says free (_F) but the recipe says Pro (layout.isPremium)")
        if slides > FREE_SLIDES:
            raise Problem(
                f"free with {slides} slides: after closing it, people would need Pro to save it again "
                f"(free templates have at most {FREE_SLIDES} slides)"
            )
    return slides, width // slides, height


def _check_image(path: Path, aspect: float, what: str, report: Report) -> None:
    try:
        with Image.open(path) as image:
            image.load()  # a half-copied file still has a readable header
            width, height = image.size
    except (OSError, SyntaxError, ValueError) as error:
        raise Problem(f"{path.name} can't be opened ({error})") from None
    if abs(width / height / aspect - 1) > ASPECT_TOLERANCE:
        raise Problem(f"{path.name} is {width}×{height}, {what} should be {aspect:.3f} times as wide as it is tall")
    if max(width, height) < RECOMMENDED_LONG_SIDE:
        report.note(path, f"{width}×{height} will look soft, export at {RECOMMENDED_LONG_SIDE} px or more")
    if (size := path.stat().st_size) > HEAVY_IMAGE_BYTES:
        report.note(path, f"{size // 1000} KB is heavy for a preview")


def _served_name(recipe: Path, report: Report) -> str:
    """The file name the app downloads: the newest ``Name.r2.json`` copy, or ``Name.json`` itself."""
    copies = {}
    for path in recipe.parent.glob("*.json"):
        match = RECIPE_REVISION.search(path.stem)
        if match and path.stem[: match.start()] == recipe.stem:
            copies[int(match["number"])] = path
    if not copies:
        return recipe.name
    newest = copies[max(copies)]
    if newest.read_bytes() != recipe.read_bytes():
        report.note(recipe, f"differs from {newest.name}, so people who opened it before keep the old one (add .r{max(copies) + 1})")
        return recipe.name
    return newest.name


def _make_entry(
    recipe: Path, cover: Path | None, slide_images: dict[int, Path], folder_premium: bool | None, report: Report
) -> dict:
    title, is_premium = _store_stem_to_name_and_premium(
        recipe.stem, default_premium=True, folder_premium_default=folder_premium
    )
    slides, slide_width, slide_height = _read_canvas(recipe, is_premium)

    if cover is None:
        raise Problem(f"the cover {_clean_stem_premium_suffix(recipe.stem)}.jpg is missing")
    if missing := [n for n in range(1, slides + 1) if n not in slide_images]:
        raise Problem(f"slide image missing for slide {', '.join(map(str, missing))} of {slides}")
    if extra := sorted(n for n in slide_images if not 1 <= n <= slides):
        raise Problem(
            f"image for slide {', '.join(map(str, extra))}, but the template has {slides} slides "
            "(images from an older export?)"
        )

    aspect = slide_width / slide_height
    _check_image(cover, aspect * COVER_SLIDES, "a cover", report)
    previews = [slide_images[n] for n in range(1, slides + 1)]
    for path in previews:
        _check_image(path, aspect, "a slide", report)

    folder = recipe.parent.name
    folder_label, _ = _folder_display_base_and_premium_default(folder)
    return {
        "id": f"carousel_{_slugify(folder)}__{_slugify(_clean_stem_premium_suffix(recipe.stem))}",
        "title": title,
        "category": f"{_title_from_stem(folder_label)} Carousels",  # own store tab and Home row per event; ids and files keep the folder
        "category_folder": folder,
        "recipe": recipe.name,
        "preview": cover.name,
        "is_premium": is_premium,
        "neutral_empty_slots": True,
        "min_app": MIN_APP,
        "slides": slides,
        "slide_width": slide_width,
        "slide_height": slide_height,
        "slide_previews": [p.name for p in previews],
    }


def collect_entries(root: Path, report: Report) -> list[dict]:
    entries: dict[str, dict] = {}
    if not root.is_dir():
        return []

    for stray in sorted(root.glob("*.json")):
        if stray.name not in (INDEX_NAME, "templates_index.json", "templates_index_unlocked.json", _TEMPLATE_STORE_ORDER_FILE):
            report.problem(stray, "put it in an event folder, for example Templates/Christmas/")

    for pack in _template_packs(root):
        covers, slides = _cover_images(pack), _slide_images(pack)
        _, folder_premium = _folder_display_base_and_premium_default(pack.name)
        regular, others = _split_template_recipes(pack)
        regular_names = {_template_key(r.stem): r.name for r in regular}
        for recipe in others:
            key = _template_key(recipe.stem)
            try:
                if key in regular_names:
                    raise Problem(f"same name as the regular template {pack.name}/{regular_names[key]}")
                entry = _make_entry(recipe, covers.get(key), slides.get(key, {}), folder_premium, report)
                if other := entries.get(entry["id"]):
                    raise Problem(f"same name as {other['category_folder']}/{other['recipe']}")
                entries[entry["id"]] = entry
            except Problem as problem:
                report.problem(recipe, str(problem))

        for key in sorted(slides.keys() - {_template_key(r.stem) for r in others}):
            report.note(next(iter(slides[key].values())), "slide image without a recipe, it is not used")

    return sorted(entries.values(), key=lambda e: e["id"])


def place_among_regular(carousels: list[dict], regular: list[dict], order_path: Path) -> tuple[list[dict], list[str]]:
    """Carousels in store order, each naming the regular template it follows (``after``, "" = first of all).

    The app merges the two indexes with it, so both kinds follow the same ``store_order.json``. Also returns
    the order of all event folders.
    """
    ordered, pack_order = _apply_template_store_order(regular + carousels, order_path)
    placed: list[dict] = []
    previous = ""
    for entry in ordered:
        if "slides" in entry:
            placed.append({**entry, "after": previous})
        else:
            previous = entry["id"]
    return placed, pack_order


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, default=REPO / "Templates", help="folder to scan")
    parser.add_argument("--check", action="store_true", help="report problems, write nothing, exit 1 if there are any")
    args = parser.parse_args()

    report = Report()
    entries = collect_entries(args.dir, report)
    summary = f"{len(entries)} carousel(s), {report.problems} problem(s)"
    if args.check:
        for e in entries:
            print(f"[carousel-index] ok: {e['category_folder']}/{e['recipe']}: {e['slides']} slides "
                  f"{e['slide_width']}:{e['slide_height']}, {'Pro' if e['is_premium'] else 'free'}")
        print(f"[carousel-index] {summary}")
        return 1 if report.problems else 0

    _attach_search_tags("carousels", entries)
    regular, _ = _collect_regular_templates(args.dir)
    entries, pack_order = place_among_regular(entries, regular, args.dir / _TEMPLATE_STORE_ORDER_FILE)
    for entry in entries:  # after sorting: store_order.json knows the plain names
        entry["recipe"] = _served_name(args.dir / entry["category_folder"] / entry["recipe"], report)
    output = args.dir / INDEX_NAME
    version = _write_versioned_manifest(
        output, "templates", entries, preserve_order=True, extra={"pack_order": pack_order}
    )
    print(f"[carousel-index] v{version}: {summary} → {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
