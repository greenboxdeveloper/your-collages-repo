"""python3 -m unittest discover -s scripts -p "test_*.py"   (needs Pillow and numpy for the filter list)"""

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_content_state as state_script  # noqa: E402
import generate_enhanced_manifest as manifests  # noqa: E402

UNLOCKED = "Templates/templates_index_unlocked.json"


def quiet(function, *args, **kwargs):
    """Return value and everything that was printed."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        return function(*args, **kwargs), out.getvalue()


class ContentStateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        fields = {"templates": "templates", "carousels": "templates", "layouts": "layouts"}
        for name, path in state_script.LISTS.items():
            self.write(path, {"version": "1.0", fields.get(name, "categories"): [{"id": name}]})
        self.write(UNLOCKED, {"version": "1.3", "templates": [{"id": "unlocked"}]})
        self.source({"settings": "1", "versions": {}})

    def write(self, path, doc):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(doc if isinstance(doc, str) else json.dumps(doc, indent=2), encoding="utf-8")

    def source(self, doc):
        self.write(state_script.SOURCE, doc)

    def run_script(self):
        code, printed = quiet(state_script.main, self.root)
        self.assertEqual(code, 0, printed)
        return json.loads((self.root / state_script.OUTPUT).read_bytes())

    def served_mark(self, path):
        return hashlib.sha256((self.root / path).read_bytes()).hexdigest()[:16]

    def test_marks_are_the_hashes_of_the_served_files(self):
        lists = self.run_script()["lists"]
        self.assertEqual({name: entry["path"] for name, entry in lists.items()}, state_script.LISTS)
        for entry in lists.values():
            self.assertEqual(entry["mark"], self.served_mark(entry["path"]))

    def test_second_run_writes_the_same_bytes(self):
        self.run_script()
        first = (self.root / state_script.OUTPUT).read_bytes()
        self.run_script()
        self.assertEqual((self.root / state_script.OUTPUT).read_bytes(), first)

    def test_only_the_changed_list_gets_a_new_mark(self):
        before = self.run_script()["lists"]
        self.write(state_script.LISTS["stickers"], {"version": "1.1", "categories": [{"id": "stickers"}, {"id": "new"}]})
        after = self.run_script()["lists"]
        self.assertEqual([name for name in before if before[name] != after[name]], ["stickers"])

    def test_hand_written_parts(self):
        self.source({"settings": "2 paywall", "versions": {"3.2.7": {"templates": UNLOCKED}}})
        state = self.run_script()
        self.assertEqual(state["settings"], "2 paywall")
        self.assertEqual(state["versions"], {"3.2.7": {"templates": {"path": UNLOCKED, "mark": self.served_mark(UNLOCKED)}}})
        self.assertEqual(state["lists"]["templates"]["path"], state_script.LISTS["templates"])

    def test_hand_written_parts_are_optional(self):
        self.source({})
        self.assertEqual(set(self.run_script()), {"format", "lists"})

    def test_a_mistake_stops_the_run_and_keeps_the_old_file(self):
        self.run_script()
        before = (self.root / state_script.OUTPUT).read_bytes()
        self.write("scripts/secret.json", {"templates": []})
        mistakes = {
            "no JSON": "{",
            "no object": [],
            "unknown field": {"setting": "2"},
            "settings as a number": {"settings": 2},
            "version that never reads it": {"versions": {"3.2.5": {"templates": UNLOCKED}}},
            "no version": {"versions": {"new": {"templates": UNLOCKED}}},
            "empty version": {"versions": {"3.2.7": {}}},
            "unknown list": {"versions": {"3.2.7": {"template": UNLOCKED}}},
            "missing file": {"versions": {"3.2.7": {"templates": "Templates/none.json"}}},
            "other kind of list": {"versions": {"3.2.7": {"templates": state_script.LISTS["stickers"]}}},
            "file the server doesn't have": {"versions": {"3.2.7": {"templates": "scripts/secret.json"}}},
            "address outside": {"versions": {"3.2.7": {"templates": "../x.json"}}},
            "absolute address": {"versions": {"3.2.7": {"templates": "/Templates/templates_index.json"}}},
            "address as a number": {"versions": {"3.2.7": {"templates": 1}}},
        }
        for name, doc in mistakes.items():
            with self.subTest(name):
                self.source(doc)
                code, printed = quiet(state_script.main, self.root)
                self.assertEqual(code, 1)
                self.assertIn("::error::", printed)
                self.assertEqual((self.root / state_script.OUTPUT).read_bytes(), before)

    def test_a_broken_or_missing_list_stops_the_run(self):
        for doc in ("{", None):
            if doc is None:
                (self.root / state_script.LISTS["fonts"]).unlink()
            else:
                self.write(state_script.LISTS["fonts"], doc)
            code, printed = quiet(state_script.main, self.root)
            self.assertEqual(code, 1)
            self.assertIn("Fonts/font_catalog.json", printed)


class FilterListTests(unittest.TestCase):
    """The filter list got a new version at every run, because the preview addresses are added afterwards."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "Filters/StockImage").mkdir(parents=True)
        (self.root / "Filters/Warm").mkdir()
        manifests.Image.new("RGB", (40, 30), (200, 120, 40)).save(self.root / "Filters/StockImage/a.jpg")
        self.lut("Sun", 0)

    def lut(self, name, shift):
        picture = manifests.Image.new("RGB", (512, 512))
        picture.putdata([((x % 64 * 4 + shift) % 256, y % 64 * 4, y // 64 * 8 + x // 64) for y in range(512) for x in range(512)])
        picture.save(self.root / f"Filters/Warm/{name}.png")

    def generate(self):
        filters, output = self.root / "Filters", self.root / "Filters/filter_manifest.json"
        code, printed = quiet(manifests.generate_filter_manifest, filters, output, "https://example.com")
        self.assertEqual(code, 0, printed)
        code, printed = quiet(manifests.generate_filter_previews_and_attach_to_manifest, repo_root=self.root, filter_manifest_path=output,
                              filters_dir=filters, stock_dir=filters / "StockImage", previews_root=self.root, base_url="https://example.com")
        self.assertEqual(code, 0, printed)
        data = output.read_bytes()
        self.assertIn(b"previewFilteredUrl", data, printed)
        return data, json.loads(data)["version"]

    def test_no_change_keeps_the_file(self):
        first = self.generate()
        self.assertEqual(self.generate(), first)

    def test_a_new_filter_changes_the_version(self):
        _, first = self.generate()
        self.lut("Moon", 0)
        self.assertNotEqual(self.generate()[1], first)

    def test_a_corrected_filter_changes_the_version(self):
        _, first = self.generate()
        self.lut("Sun", 90)
        self.assertNotEqual(self.generate()[1], first)


class WorkflowTests(unittest.TestCase):
    def test_the_step_runs_after_the_generators_and_before_the_upload(self):
        text = (state_script.ROOT / ".github/workflows/generate-manifest.yml").read_text(encoding="utf-8")
        step = text.index("python scripts/generate_content_state.py")
        for generator in ("generate_carousel_index.py", "generate_enhanced_manifest.py", "generate_whats_new.py"):
            self.assertLess(text.index(f"python scripts/{generator}"), step)
        self.assertLess(step, text.index("cloudflare/wrangler-action"))
        self.assertIn(f"{state_script.OUTPUT} \\\n", text[text.index("git add "):])

    def test_names_the_app_knows_are_still_there(self):
        self.assertLessEqual({"templates", "carousels", "stickers", "backgrounds", "frames", "polaroid_frames", "shapes", "fonts", "filters",
                              "png_templates", "layouts"}, set(state_script.LISTS))


if __name__ == "__main__":
    unittest.main()
