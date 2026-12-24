#!/usr/bin/env python3
"""
Auto-tag OTA assets for in-app search (macOS only — uses Apple Vision on-device).

Reads the generated manifests to find each item's image, runs Vision (object/scene labels,
plus OCR text for template previews) and a simple dominant-colour pass, then writes
``search_tags.json`` at the repo root. The manifest generator merges those tags into
``templates_index.json`` / ``carousel_index.json`` / sticker / background manifests as each item's ``tags`` list.

Run on your Mac after adding new content (CI can't run Vision; it only reads search_tags.json):

    python3 scripts/autotag_assets.py                 # tag new/changed items only
    python3 scripts/autotag_assets.py --kinds templates --dry-run --limit 10
    python3 scripts/autotag_assets.py --refresh       # re-tag everything

Hand edits in search_tags.json are kept forever:
    "add":    extra tags you want (e.g. ["family", "xmas"])
    "remove": auto tags that are wrong for this item
Only "auto" is rewritten by this script.
"""
from __future__ import annotations

import argparse
import colorsys
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TAGS_PATH = REPO / "search_tags.json"
TAGGER_SRC = REPO / "scripts" / "autotag" / "vision_tagger.swift"
TAGGER_BIN = REPO / "scripts" / "autotag" / ".build" / "vision_tagger"
TRANSLATOR_SRC = REPO / "scripts" / "autotag" / "tag_translator.swift"
TRANSLATOR_BIN = REPO / "scripts" / "autotag" / ".build" / "tag_translator"
# Editable cache: fix a bad translation here and it is kept on future runs.
TRANSLATE_TIMEOUT = 3600  # seconds per language
TRANSLATE_WORKERS = 6
TRANSLATION_CACHE = REPO / "scripts" / "autotag" / "tag_translations.json"
# Shipped to the app: one small file per language, downloaded only for the phone's language.
SEARCH_TAGS_DIR = REPO / "SearchTags"

# App Store locales the listing ships in (Translation framework skips any it can't do on-device).
TRANSLATE_LANGS = [
    "de", "es", "fr", "it", "pt", "nl", "sv", "nb", "da", "fi", "pl", "cs", "hu", "el", "hr", "ro",
    "ru", "uk", "tr", "ar", "he", "hi", "ja", "ko", "zh-Hans", "zh-Hant", "th", "vi", "id", "ms", "sk", "ca",
]
# Languages written without spaces: use the plain translation instead of frame-stripping.
NO_SPACE_LANGS = {"ja", "zh-Hans", "zh-Hant", "th"}
TITLE_WORD_DROP = {"asset", "untitled", "copy", "final", "new", "template", "collage", "frame", "sticker"}
MAX_AUTO_TAGS = 14
LABEL_MIN_CONFIDENCE = {"templates": 0.3, "carousels": 0.3, "stickers": 0.25, "backgrounds": 0.3}

# Vision labels that say nothing useful to a person searching for a design.
LABEL_DROP = {
    "structure", "sign", "material", "textile", "document", "text", "paper", "art", "illustration",
    "drawing", "graphic", "cartoon", "people", "adult", "teen", "clothing", "portrait", "screenshot",
    "chart", "diagram", "liquid", "water_body", "outdoor", "indoor", "conveyance", "machine",
    "consumer_electronics", "electronics", "games", "toy", "polka_dots", "lineart", "raw_glass",
    "blackboard", "printed_page", "printed_circuit_board", "jacket", "shirt", "footwear",
    "land", "recreation", "illustrations", "decoration", "optical_equipment", "arthropods",
    "sports_equipment", "building", "furniture", "container", "tool", "vehicle", "food",
}
# Template previews contain sample photos — labels about the people/clothes in them are noise.
LABEL_DROP_TEMPLATES = {"child", "baby", "sunglasses", "eyeglasses", "hat", "dress", "smile", "selfie"}
# Rename to the word people actually type.
LABEL_RENAME = {
    "child": "kids", "baby": "baby", "christmas_decoration": "christmas", "christmas_tree": "christmas tree",
    "jack_o_lantern": "halloween pumpkin", "wedding": "wedding", "celebration": "party",
    "string_instrument": "music", "musical_instrument": "music", "canine": "dog", "feline": "cat",
    "bird": "bird", "sky": "sky", "beach": "beach", "flower": "flowers", "flower_arrangement": "flowers",
    "foliage": "leaves", "heart_shape": "heart", "valentine": "valentine",
    "sunset_sunrise": "sunset", "blue_sky": "sky", "pyrotechnics": "fireworks", "sparkler": "fireworks",
    "raptor": "bird", "marsupial": "animal", "arachnid": "spider",
}
# OCR words accepted even though they're not dictionary words.
OCR_ALLOW = {"usa", "4th", "xmas", "bday", "nye", "valentine", "valentines", "halloween", "selfie",
             "bff", "hbd", "mom", "mum", "dad", "omg", "lol", "bestie", "besties", "noel", "ramadan", "eid", "diwali"}
# OCR words to ignore (stopwords + filler that appears on cards).
OCR_STOP = set("""
a an and are as at be but by for from has have i in is it its me my of on or our the this to up us we
with you your yours all every may can will just more most so very into out over than then there these
they their them was were been being not no yes do does did here hello hey love's let lets make made
""".split())

COLOR_NAMES = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")


# --------------------------------------------------------------------------- helpers

def norm_tag(s: str) -> str:
    s = s.lower().replace("_", " ").replace("’", "'")
    # Keep combining marks: they are the vowels of Hindi and Thai words.
    s = "".join(c if c.isalnum() or c in "' " or unicodedata.category(c)[0] == "M" else " " for c in s)
    return re.sub(r"\s+", " ", s).strip()


def dedupe(seq):
    seen, out = set(), []
    for x in seq:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def file_fingerprint(path: Path) -> str:
    st = path.stat()
    return hashlib.sha1(f"{path.name}:{st.st_size}:{int(st.st_mtime)}".encode()).hexdigest()[:12]


def _ensure_binary(src: Path, out: Path, extra: list[str]) -> Path:
    if sys.platform != "darwin":
        sys.exit("autotag_assets.py needs macOS (Apple Vision / Translation). CI only reads its output.")
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        out.parent.mkdir(parents=True, exist_ok=True)
        print(f"[autotag] compiling {out.name}…", file=sys.stderr)
        env = dict(os.environ)
        env.setdefault("DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer")
        subprocess.run(["swiftc", "-O", *extra, str(src), "-o", str(out)], check=True, env=env)
    return out


def ensure_tagger() -> Path:
    return _ensure_binary(TAGGER_SRC, TAGGER_BIN, [])


def run_vision(paths: list[Path], ocr: bool) -> dict[str, dict]:
    if not paths:
        return {}
    cmd = [str(ensure_tagger())] + (["--ocr"] if ocr else [])
    proc = subprocess.run(cmd, input="\n".join(str(p) for p in paths), capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"[autotag] vision_tagger failed: {proc.stderr[-500:]}")
    out = {}
    for line in proc.stdout.splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        out[rec.get("path", "")] = rec
    return out


def dominant_colors(path: Path, max_colors: int = 2) -> list[str]:
    """Rough named colours covering ≥18% of visible pixels (ignores transparency)."""
    try:
        from PIL import Image
    except ImportError:
        return []
    try:
        with Image.open(path) as im:
            im = im.convert("RGBA")
            im.thumbnail((64, 64))
            px = list(im.get_flattened_data()) if hasattr(im, "get_flattened_data") else list(im.getdata())
    except Exception:
        return []
    counts: dict[str, int] = {}
    visible = 0
    for r, g, b, a in px:
        if a < 128:
            continue
        visible += 1
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if l > 0.9:
            name = "white"
        elif l < 0.12:
            name = "black"
        elif s < 0.18:
            name = "gray"
        else:
            deg = h * 360
            if deg < 15 or deg >= 340:
                name = "red" if l < 0.7 else "pink"
            elif deg < 40:
                name = "orange" if l > 0.35 else "brown"
            elif deg < 65:
                name = "yellow" if l > 0.35 else "brown"
            elif deg < 160:
                name = "green"
            elif deg < 195:
                name = "teal"
            elif deg < 255:
                name = "blue"
            elif deg < 290:
                name = "purple"
            else:
                name = "pink"
        counts[name] = counts.get(name, 0) + 1
    if not visible:
        return []
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    # Only report chromatic colours (and black/white when they dominate) — "gray" is rarely searched.
    names = [n for n, c in ranked if c / visible >= 0.18 and n != "gray"]
    return names[:max_colors]


_DICT: set[str] | None = None


def english_words() -> set[str]:
    """macOS ships /usr/share/dict/words; used to drop OCR misreads of decorative fonts."""
    global _DICT
    if _DICT is None:
        try:
            _DICT = {w.strip().lower() for w in open("/usr/share/dict/words", encoding="utf-8", errors="ignore")}
        except OSError:
            _DICT = set()
    return _DICT


def is_real_word(w: str) -> bool:
    if w in OCR_ALLOW:
        return True
    if not w.isalpha() or len(w) < 3:
        return False
    words = english_words()
    if not words:
        return True
    return w in words or (w.endswith("s") and w[:-1] in words) or (w.endswith("'s") and w[:-2] in words)


def tags_from_vision(rec: dict, kind: str) -> list[str]:
    tags: list[str] = []
    # OCR first: the words printed on a template are what people search for ("happy 4th", "be my valentine").
    for line in rec.get("text", []) or []:
        for w in norm_tag(line).split():
            w = w.removesuffix("'s")
            if w not in OCR_STOP and is_real_word(w):
                tags.append(w)
    min_c = LABEL_MIN_CONFIDENCE.get(kind, 0.3)
    for lab in rec.get("labels", []) or []:
        if lab.get("c", 0) < min_c:
            continue
        ident = lab.get("id", "")
        if ident in LABEL_DROP or (kind in TEMPLATE_INDEXES and ident in LABEL_DROP_TEMPLATES):
            continue
        tags.append(norm_tag(LABEL_RENAME.get(ident, ident)))
    return tags


# --------------------------------------------------------------------------- manifest walkers
# Each yields (item_id, title, image_path). Ids come straight from the generated manifests, so
# they always match what the app sees.

def _find_image(folder: Path, file_name: str) -> Path | None:
    p = folder / file_name
    if p.suffix and p.exists():
        return p
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        if (folder / f"{file_name}{ext}").exists():
            return folder / f"{file_name}{ext}"
    # Generator strips _F/_PR from fileName; the file on disk may still carry it.
    stem = Path(file_name).stem
    for cand in sorted(folder.glob(f"{glob_escape(stem)}*")):
        if cand.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and not cand.stem.endswith("_preview"):
            return cand
    return None


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]\*\?])", r"[\1]", s)


TEMPLATE_INDEXES = {
    "templates": REPO / "Templates" / "templates_index.json",
    "carousels": REPO / "Templates" / "carousel_index.json",  # tagged from the cover image
}


def template_entries(kind: str) -> list[dict]:
    return json.loads(TEMPLATE_INDEXES[kind].read_text()).get("templates", [])


def walk_templates(kind: str):
    for e in template_entries(kind):
        p = TEMPLATE_INDEXES[kind].parent / e.get("category_folder", "") / e.get("preview", "")
        yield e["id"], e.get("title", ""), (p if p.exists() else None), ""


def walk_category_manifest(path: Path, items_key: str, root: Path):
    doc = json.loads(path.read_text())
    for cat in doc.get("categories", []):
        folder = root / (cat.get("remoteFolderName") or cat.get("name") or "")
        for it in cat.get(items_key, []):
            if it.get("source", "ota") != "ota" or not it.get("fileName"):
                continue
            yield it["id"], it.get("name", ""), _find_image(folder, it["fileName"]), cat.get("name", "")


KINDS = {
    "templates": (lambda: walk_templates("templates"), True),
    "carousels": (lambda: walk_templates("carousels"), True),
    "stickers": (lambda: walk_category_manifest(REPO / "Stickers" / "sticker_store_manifest.json", "stickers", REPO / "Stickers"), False),
    "backgrounds": (lambda: walk_category_manifest(REPO / "Backgrounds" / "background_store_manifest.json", "backgrounds", REPO / "Backgrounds"), False),
}


# --------------------------------------------------------------------------- translations

def final_tags(rec: dict) -> list[str]:
    remove = {norm_tag(t) for t in rec.get("remove", [])}
    auto = [t for t in rec.get("auto", []) if t not in remove]
    return dedupe([norm_tag(t) for t in rec.get("add", [])] + auto)


def search_vocabulary(store: dict) -> list[str]:
    """Every English word/phrase a user might type in another language: tags, categories, title words."""
    vocab: list[str] = []
    for kind in KINDS:
        for rec in store.get(kind, {}).values():
            vocab += final_tags(rec)
    cats: list[str] = []
    try:
        carousels = template_entries("carousels")
        if carousels:
            cats.append("carousel")  # the app finds every carousel by this word
        for e in template_entries("templates") + carousels:
            cats.append(e.get("category", ""))
            cats += [w for w in norm_tag(e.get("title", "")).split() if is_real_word(w)]
        for mf, key in (("Stickers/sticker_store_manifest.json", "stickers"),
                        ("Backgrounds/background_store_manifest.json", "backgrounds")):
            for c in json.loads((REPO / mf).read_text()).get("categories", []):
                cats.append(c.get("name", ""))
    except (OSError, json.JSONDecodeError):
        pass
    for c in cats:
        c = norm_tag(re.sub(r"_(pr|f)$", "", c, flags=re.I))
        if c:
            vocab.append(c)
    return sorted({v for v in vocab if v and v not in TITLE_WORD_DROP and not v.isdigit()})


def _strip_frame(lang: str, raw: dict[str, dict]) -> dict[str, str]:
    """Remove the 'a collage with' frame from context translations, found statistically per language."""
    if lang in NO_SPACE_LANGS:
        return {t: norm_tag(v.get("plain", "")) for t, v in raw.items() if v.get("plain")}
    docs = {t: norm_tag(v.get("context", "")).split() for t, v in raw.items()}
    df: dict[str, int] = {}
    for words in docs.values():
        for w in set(words):
            df[w] = df.get(w, 0) + 1
    n = max(1, len(docs))
    frame = {w for w, c in df.items() if c / n >= 0.3} if n >= 8 else set()
    out = {}
    for term, words in docs.items():
        core = " ".join(w for w in words if w not in frame)
        plain = norm_tag(raw[term].get("plain", ""))
        # Fall back to the plain translation when stripping fails or looks wrong.
        if not core or len(core.split()) > len(term.split()) + 2:
            core = plain
        if core:
            out[term] = core
    return out


def update_translations(store: dict, langs: list[str]) -> None:
    vocab = search_vocabulary(store)
    cache = json.loads(TRANSLATION_CACHE.read_text()) if TRANSLATION_CACHE.exists() else {}
    need = {lang: [t for t in vocab if t not in cache.get(lang, {})] for lang in langs}
    todo_langs = [l for l, terms in need.items() if terms]
    if todo_langs:
        all_terms = sorted({t for l in todo_langs for t in need[l]})
        print(f"[autotag] translating {len(all_terms)} term(s) into {len(todo_langs)} language(s) on-device…", file=sys.stderr)
        binp = _ensure_binary(TRANSLATOR_SRC, TRANSLATOR_BIN, ["-parse-as-library"])
        # One process per language with a timeout: a stalled language model can't block the rest,
        # and each finished language is saved straight away (re-runs resume where they stopped).
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def run(lang):
            try:
                proc = subprocess.run([str(binp)], input=json.dumps({"langs": [lang], "terms": need[lang]}),
                                      capture_output=True, text=True, timeout=TRANSLATE_TIMEOUT)
            except subprocess.TimeoutExpired:
                return lang, None, "timed out"
            if proc.returncode != 0:
                return lang, None, f"failed {proc.stderr[-200:]}"
            result = json.loads(proc.stdout or "{}")
            why = result.pop("_skipped", {}).get(lang)
            return lang, (None if why else result.get(lang, {})), why

        # Apple's translator is slow per phrase (~0.7 s) but runs languages in parallel well.
        with ThreadPoolExecutor(max_workers=TRANSLATE_WORKERS) as pool:
            futures = [pool.submit(run, lang) for lang in todo_langs]
            for n, fut in enumerate(as_completed(futures), 1):
                lang, raw, why = fut.result()
                if raw is None:
                    print(f"[autotag]   {n}/{len(todo_langs)} {lang}: skipped ({why})", file=sys.stderr, flush=True)
                    continue
                cache.setdefault(lang, {}).update({t: v for t, v in _strip_frame(lang, raw).items() if t in need[lang]})
                TRANSLATION_CACHE.parent.mkdir(parents=True, exist_ok=True)
                TRANSLATION_CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
                print(f"[autotag]   {n}/{len(todo_langs)} {lang}: {len(raw)} terms", file=sys.stderr, flush=True)

    write_search_tag_files(cache, vocab)


def write_search_tag_files(cache: dict, vocab: list[str]) -> None:
    """Reverse maps for the app (SearchTags/<lang>.json): localized phrase -> English terms.
    Cache values may be a string or a list of strings (several local words for one term)."""
    SEARCH_TAGS_DIR.mkdir(exist_ok=True)
    vocab_set = set(vocab)
    written = []
    for lang, table in sorted(cache.items()):
        rev: dict[str, list[str]] = {}
        for en, locs in table.items():
            if en not in vocab_set:
                continue
            for loc in (locs if isinstance(locs, list) else [locs]):
                loc = norm_tag(loc)
                if loc and loc != en:
                    rev.setdefault(loc, [])
                    if en not in rev[loc]:
                        rev[loc].append(en)
        body = {"lang": lang, "terms": dict(sorted(rev.items()))}
        digest = hashlib.sha1(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]
        body = {"version": digest, **body}
        (SEARCH_TAGS_DIR / f"{lang}.json").write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n")
        written.append(f"{lang}({len(rev)})")
    index = {"languages": sorted(cache.keys())}
    (SEARCH_TAGS_DIR / "index.json").write_text(json.dumps(index) + "\n")
    print(f"[autotag] SearchTags/: {', '.join(written)}")


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kinds", default="templates,carousels,stickers,backgrounds")
    ap.add_argument("--refresh", action="store_true", help="re-tag items even if the image is unchanged")
    ap.add_argument("--dry-run", action="store_true", help="print tags, don't write search_tags.json")
    ap.add_argument("--limit", type=int, default=0, help="only process the first N items per kind (testing)")
    ap.add_argument("--no-translate", action="store_true", help="skip SearchTags/<lang>.json translation")
    ap.add_argument("--langs", default=",".join(TRANSLATE_LANGS), help="comma-separated target languages")
    args = ap.parse_args()

    store = json.loads(TAGS_PATH.read_text()) if TAGS_PATH.exists() else {}
    store.setdefault("version", 1)
    store["_help"] = (
        "Generated by scripts/autotag_assets.py (Apple Vision, run on a Mac). "
        "Edit only 'add' / 'remove'; 'auto' is rewritten on every run. Final tags = auto - remove + add."
    )

    for kind in [k.strip() for k in args.kinds.split(",") if k.strip()]:
        if kind not in KINDS:
            print(f"[autotag] unknown kind {kind!r}", file=sys.stderr)
            continue
        walker, ocr = KINDS[kind]
        section = store.setdefault(kind, {})
        todo: list[tuple[str, str, Path]] = []
        missing = 0
        seen_ids = set()
        pack_of: dict[str, str] = {}
        for n, (item_id, title, img, pack) in enumerate(walker()):
            if args.limit and n >= args.limit:
                break
            seen_ids.add(item_id)
            pack_of[item_id] = pack
            rec = section.setdefault(item_id, {"auto": [], "add": [], "remove": []})
            if img is None:
                missing += 1
                continue
            fp = file_fingerprint(img)
            if args.refresh or rec.get("_fp") != fp or not rec.get("auto"):
                todo.append((item_id, title, img))
                rec["_fp"] = fp

        results = run_vision([p for _, _, p in todo], ocr=ocr)
        for item_id, title, img in todo:
            vis = results.get(str(img), {})
            title_words = set(norm_tag(title).split())
            # Pack name words ("Bold Hearts" -> hearts) give context Vision can't see in flat art.
            pack_words = [w for w in norm_tag(re.sub(r"_(pr|f)$", "", pack_of.get(item_id, ""), flags=re.I)).split()
                          if len(w) >= 3 and w not in OCR_STOP]
            tags = pack_words + tags_from_vision(vis, kind) + dominant_colors(img)
            # Drop words already in the title (search covers those) and keep the list short.
            tags = [t for t in dedupe(tags) if t not in title_words][:MAX_AUTO_TAGS]
            section[item_id]["auto"] = tags
            if args.dry_run:
                print(f"  {kind[:-1]:<10} {title[:28]:<28} → {', '.join(tags) or '—'}")

        if not args.limit:
            # Forget items that no longer exist in the manifest (keeps the file tidy).
            for gone in [k for k in section if k not in seen_ids]:
                del section[gone]
        print(f"[autotag] {kind}: {len(todo)} tagged, {len(seen_ids) - len(todo) - missing} unchanged, {missing} image(s) not found")

    if args.dry_run:
        print("[autotag] dry run — search_tags.json not written")
        return 0
    TAGS_PATH.write_text(json.dumps(store, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    print(f"[autotag] wrote {TAGS_PATH.relative_to(REPO)}")
    if not args.no_translate:
        update_translations(store, [l.strip() for l in args.langs.split(",") if l.strip()])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
