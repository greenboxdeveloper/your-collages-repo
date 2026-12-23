#!/usr/bin/env python3
"""Generate ``CarouselTemplates/carousel_index.json``, the app's catalog of carousel templates (3.2.5+).

Carousels have their own folder and index because app versions before 3.2.5 can't show slides and
can't skip an entry they don't understand. They never read this index, so nothing here reaches them.

    CarouselTemplates/<Pack>/<Name>.json         recipe, from the app's template exporter
                             <Name>.jpg          cover: slide 1 plus the first half of slide 2
                             <Name>_s1.jpg …     one image per slide

``_F`` at the end of the recipe name makes the template free (``Name_F.json``; the images can keep
their names), otherwise it is Pro. ``CarouselTemplates/store_order.json`` sets the order.

A template with a problem is left out of the index and reported, and the rest are published, so one
bad export never holds back other content.

    python3 scripts/generate_carousel_index.py --check    # report problems, write nothing, exit 1 if any
    python3 scripts/generate_carousel_index.py            # write the index
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from PIL import Image

from generate_enhanced_manifest import (
    _JSON_TEMPLATE_PREVIEW_EXTS,
    _TEMPLATE_STORE_ORDER_FILE,
    _apply_template_store_order,
    _attach_search_tags,
    _clean_stem_premium_suffix,
    _folder_display_base_and_premium_default,
    _slugify,
    _store_stem_to_name_and_premium,
    _write_versioned_manifest,
)

REPO = Path(__file__).resolve().parents[1]
INDEX_NAME = "carousel_index.json"

# These mirror the app: TemplateStoreCatalog.IndexPayload.Entry.carousel, CarouselSlideGate and
# TemplateSandboxPreviewRenderer.carouselPreviewViewports.
CATEGORY = "Carousel"  # the Template Store tab
MIN_APP = "3.2.5"
MIN_SLIDES, MAX_SLIDES = 2, 20
FREE_SLIDES = 10
COVER_SLIDES = 1.5

ASPECT_TOLERANCE = 0.01
RECOMMENDED_LONG_SIDE = 1080
HEAVY_IMAGE_BYTES = 600_000

SLIDE_STEM = re.compile(r"^(?P<name>.+)_s(?P<number>\d+)$", re.IGNORECASE)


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


def _key(stem: str) -> str:
    """Same for a recipe and its images, whatever their case and with or without ``_F`` / ``_PR``."""
    return _clean_stem_premium_suffix(stem).lower()


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _collect_images(pack: Path) -> tuple[dict[str, Path], dict[str, dict[int, Path]]]:
    """Covers and slide images in a pack folder, by template key."""
    covers: dict[str, Path] = {}
    slides: dict[str, dict[int, Path]] = {}
    images = [p for p in pack.iterdir() if p.is_file() and p.suffix.lower() in _JSON_TEMPLATE_PREVIEW_EXTS]
    # Two files for the same image: the better-ranked extension wins, as in the regular index.
    images.sort(key=lambda p: (_JSON_TEMPLATE_PREVIEW_EXTS.index(p.suffix.lower()), p.name.lower()))
    for path in images:
        if match := SLIDE_STEM.match(path.stem):
            slides.setdefault(_key(match["name"]), {}).setdefault(int(match["number"]), path)
        else:
            covers.setdefault(_key(path.stem), path)
    return covers, slides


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
        raise Problem("this is a regular template, it belongs in Templates/")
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
    return {
        "id": f"carousel_{_slugify(folder)}__{_slugify(_clean_stem_premium_suffix(recipe.stem))}",
        "title": title,
        "category": CATEGORY,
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
        if stray.name not in (INDEX_NAME, _TEMPLATE_STORE_ORDER_FILE):
            report.problem(stray, "put it in a pack folder, for example CarouselTemplates/Travel/")

    packs = sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")), key=lambda p: p.name.lower())
    for pack in packs:
        covers, slides = _collect_images(pack)
        _, folder_premium = _folder_display_base_and_premium_default(pack.name)
        recipes = sorted((p for p in pack.iterdir() if p.suffix.lower() == ".json"), key=lambda p: p.name.lower())
        for recipe in recipes:
            key = _key(recipe.stem)
            try:
                entry = _make_entry(recipe, covers.get(key), slides.get(key, {}), folder_premium, report)
                if other := entries.get(entry["id"]):
                    raise Problem(f"same name as {other['category_folder']}/{other['recipe']}")
                entries[entry["id"]] = entry
            except Problem as problem:
                report.problem(recipe, str(problem))

        used = {_key(r.stem) for r in recipes}
        for key in sorted((covers.keys() | slides.keys()) - used):
            image = covers.get(key) or next(iter(slides[key].values()))
            report.note(image, "image without a recipe, it is not used")

    return sorted(entries.values(), key=lambda e: e["id"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, default=REPO / "CarouselTemplates", help="folder to scan")
    parser.add_argument("--check", action="store_true", help="report problems, write nothing, exit 1 if there are any")
    args = parser.parse_args()

    report = Report()
    entries = collect_entries(args.dir, report)
    summary = f"{len(entries)} template(s), {report.problems} problem(s)"
    if args.check:
        for e in entries:
            print(f"[carousel-index] ok: {e['category_folder']}/{e['recipe']}: {e['slides']} slides "
                  f"{e['slide_width']}:{e['slide_height']}, {'Pro' if e['is_premium'] else 'free'}")
        print(f"[carousel-index] {summary}")
        return 1 if report.problems else 0

    _attach_search_tags("carousels", entries)
    entries, _ = _apply_template_store_order(entries, args.dir / _TEMPLATE_STORE_ORDER_FILE)
    output = args.dir / INDEX_NAME
    version = _write_versioned_manifest(output, "templates", entries, preserve_order=True)
    print(f"[carousel-index] v{version}: {summary} → {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
