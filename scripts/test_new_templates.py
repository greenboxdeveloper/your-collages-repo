"""What the server run does by itself for new templates: unlocked copies for app 3.2.5 and Home rows for events.
python3 -m unittest discover -s scripts -p "test_*.py" """

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_enhanced_manifest as manifests  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
START = datetime(2027, 1, 5, 12, tzinfo=timezone.utc)

# Written by hand on purpose: spaces, order and escapes have to survive. The photo is locked too, and so is the heart.
RECIPE = """{"version": 1, "text_items": [{"text": "\\u2014 \\"stickers\\": [ {"}],
  "stickers" : [
    {"id": "frame", "is_transform_locked" : true, "x": 1.50},
    {"id": "photo", "parent_frame_sticker_id": "frame", "is_transform_locked": true},
    {"id": "heart", "is_transform_locked": true}
  ], "chrome": {"stickers": [{"id": "frame", "is_transform_locked": true}]}}
"""


class Repo(unittest.TestCase):
    """A small content repo with one hand-made row for New Year."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.blueprint = {"sections": [
            {"title": "New Year Templates", "store": "Templates", "pack": "New Year", "count": "all", "pin_top": True},
            {"title": "One Card", "store": "Templates", "file": "Old.json"},
        ]}
        self.add("New Year/Party", "Love/Old", "Summer/Old")
        (self.root / "Frames").mkdir()
        (self.root / "Frames/frame_manifest.json").write_text("{}")
        self.dates = self.root / "HomeScreen/template_dates.json"
        self.dates.parent.mkdir()
        self.dates.write_text(json.dumps({"new_year__party": None, "love__old": None, "summer__old": None}))

    def add(self, *names, recipe=RECIPE):
        for name in names:
            file = self.root / "Templates" / f"{name}.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(recipe)
            file.with_suffix(".jpg").write_bytes(b"")

    def run_server(self, days=0):
        """One run, so many days after the first one. Gives Home's rows of templates."""
        home, out = self.root / "HomeScreen", io.StringIO()
        (home / "home_screen_blueprint.json").write_text(json.dumps(self.blueprint))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            index = self.root / "Templates/templates_index.json"
            self.assertEqual(manifests.generate_json_template_index(self.root / "Templates", index), 0)
            missing = self.root / "none.json"
            self.assertEqual(manifests.generate_home_config(
                repo_root=self.root, blueprint_path=home / "home_screen_blueprint.json", output_ota=home / "home_config.json",
                output_bundle=self.root / "bundle.json", filter_manifest_path=missing, sticker_manifest_path=missing,
                background_manifest_path=missing, font_manifest_path=missing, templates_index_path=index,
                now=START + timedelta(days=days),
            ), 0)
        self.log = out.getvalue()
        self.home = json.loads((home / "home_config.json").read_text())["sections"]
        return [s["title"] for s in self.home if s["category"] == "templates" and "item" not in s]


class UnlockedCopiesTests(Repo):
    def file(self, name):
        return self.root / "Templates/Love" / name

    def listed(self, name="templates_index_unlocked.json"):
        return {t["id"]: t["recipe"] for t in json.loads((self.root / "Templates" / name).read_text())["templates"]}

    def test_a_new_template_gets_a_copy_with_only_its_photo_frames_unlocked(self):
        self.run_server()
        expected = RECIPE.replace('"is_transform_locked" : true, "x"', '"is_transform_locked" : false, "x"')
        self.assertNotEqual(expected, RECIPE)
        self.assertEqual(self.file("Old.r2.json").read_text(), expected)
        self.assertEqual(self.file("Old.json").read_text(), RECIPE)
        self.assertEqual(self.listed()["love__old"], "Old.r2.json")
        self.assertEqual(self.listed("templates_index.json")["love__old"], "Old.json")

    def test_a_copy_that_fits_stays(self):
        self.run_server()
        # Written differently, but the same recipe
        copy = json.dumps(json.loads(self.file("Old.r2.json").read_text()))
        self.file("Old.r2.json").write_text(copy)
        self.run_server()
        self.assertEqual(self.file("Old.r2.json").read_text(), copy)
        self.assertFalse(self.file("Old.r3.json").exists())

    def test_a_corrected_template_gets_the_next_name(self):
        self.run_server()
        first = self.file("Old.r2.json").read_bytes()
        self.add("Love/Old", recipe=RECIPE.replace("1.50", "2"))
        self.run_server()
        self.assertEqual(self.listed()["love__old"], "Old.r3.json")
        self.assertEqual(self.file("Old.r2.json").read_bytes(), first, "phones with the older list still ask for it")
        # Locks corrected by hand: 3.2.5 has Old.json already and would never load it again
        self.add("Love/Old", recipe=RECIPE.replace("1.50", "3").replace(": true", ": false"))
        self.run_server()
        self.assertEqual(self.listed()["love__old"], "Old.r4.json")

    def test_nothing_to_unlock_no_copy(self):
        for recipe in ('{"version": 1}', '{"stickers": null}', '{"stickers": [{"id": "a", "is_transform_locked": true}]}',
                       RECIPE.replace('locked" : true', 'locked" : false')):
            self.add("Love/Old", recipe=recipe)
            self.run_server()
            self.assertEqual(self.listed()["love__old"], "Old.json", recipe)
            self.assertNotIn("::error::", self.log)

    def test_a_template_that_cannot_be_unlocked_stays_and_is_named(self):
        two_locks = RECIPE.replace('"x": 1.50', '"more": {"is_transform_locked": true}')
        self.add("Love/Old", recipe=two_locks)
        self.run_server()
        self.assertIn("::error::No unlocked copy of Love/Old.json", self.log)
        self.assertEqual(self.listed()["love__old"], "Old.json")
        self.assertEqual(self.listed()["summer__old"], "Old.r2.json", "the others go on")

    def test_the_run_keeps_the_copies(self):
        """The bot's `git add` finds new copies in every folder, also with a space in the name."""
        self.run_server()
        workflow = (REPO / ".github/workflows/generate-manifest.yml").read_text()
        added = workflow.split("git add enhanced_manifest.json", 1)[1].split("|| true", 1)[0]
        pattern = "Templates/*.r[0-9]*.json"
        self.assertIn(f"            '{pattern}' \\\n", added)
        self.assertIn("            HomeScreen/template_dates.json \\\n", added)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "add", pattern], cwd=self.root, check=True)
        staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=self.root, check=True, capture_output=True, text=True)
        self.assertEqual(
            staged.stdout.split("\n")[:-1],
            ["Templates/Love/Old.r2.json", "Templates/New Year/Party.r2.json", "Templates/Summer/Old.r2.json"],
        )


class NewEventRowsTests(Repo):
    def test_without_new_templates_nothing_changes(self):
        dates = self.dates.read_bytes()
        self.assertEqual(self.run_server(), ["New Year Templates"])
        self.add("Love/Old", recipe=RECIPE.replace("1.50", "2"))
        self.assertEqual(self.run_server(1), ["New Year Templates"], "a corrected template is not new")
        self.assertEqual(self.dates.read_bytes(), dates)

    def test_a_new_template_brings_a_row_for_30_days(self):
        self.add("Love/New")
        self.assertEqual(self.run_server(), ["New Year Templates", "Love Templates"])
        row = next(s for s in self.home if s["title"] == "Love Templates")
        self.assertEqual(row, {
            "id": "templates_love_love_templates", "title": "Love Templates", "subtitle": "", "display_size": "small",
            "category": "templates", "sub_category": "Love", "count": "all",
        })
        ids = [s["id"] for s in self.home]
        self.assertEqual(ids.index(row["id"]), ids.index("templates_new_year_new_year_templates") + 1, "below the seasonal rows")
        first = self.home
        self.assertEqual(self.run_server(29), ["New Year Templates", "Love Templates"])
        self.assertEqual(self.home, first)
        self.assertEqual(self.run_server(30), ["New Year Templates"])

    def test_the_newest_template_counts(self):
        self.add("Love/New")
        self.run_server()
        self.add("Love/Newer")
        self.run_server(20)
        self.assertIn("Love Templates", self.run_server(49))
        self.assertNotIn("Love Templates", self.run_server(50))

    def test_two_rows_at_most_the_newest_first(self):
        for day, name in enumerate(("Love/New", "Mother's Day/Mum", "Easter/Egg")):
            self.add(name)
            rows = self.run_server(day)
        self.assertEqual(rows, ["New Year Templates", "Easter Templates", "Mother's Day Templates"])

    def test_a_row_by_hand_wins(self):
        self.add("Love/New", "New Year/New")
        self.blueprint["sections"].append({"title": "For two", "store": "Templates", "pack": "love", "count": 3})
        self.assertEqual(self.run_server(), ["New Year Templates", "For two"])

    def test_no_row(self):
        self.add("Love/New", "Summer/New")
        for names in (["love"], "Love"):
            self.blueprint["no_row"] = names
            self.assertEqual(self.run_server(), ["New Year Templates", "Summer Templates"])

    def test_a_template_that_comes_back_is_not_new(self):
        self.run_server()
        old = self.root / "Templates/Love/Old.json"
        old.rename(old.with_suffix(".txt"))
        self.run_server(1)
        old.with_suffix(".txt").rename(old)
        self.assertEqual(self.run_server(2), ["New Year Templates"])

    def test_a_carousel_is_not_a_reason(self):
        self.add("Love/Wide", recipe='{"chrome": {"canvas_carousel_slides": 3}}')
        self.assertEqual(self.run_server(), ["New Year Templates"])

    def test_a_missing_or_broken_file_brings_no_old_event_back(self):
        self.add("Love/New")
        self.dates.write_text("<<<<<<< broken")
        self.assertEqual(self.run_server(), ["New Year Templates"])
        self.assertIn("::error::", self.log)
        self.assertEqual(self.dates.read_text(), "<<<<<<< broken")
        self.dates.unlink()
        self.assertEqual(self.run_server(), ["New Year Templates"])
        self.assertIn("::warning::", self.log)
        self.add("Summer/New")
        self.assertEqual(self.run_server(), ["New Year Templates", "Summer Templates"])


class PublishedFilesTests(unittest.TestCase):
    def test_every_published_template_is_known(self):
        ids = {t["id"] for t in json.loads((REPO / "Templates/templates_index.json").read_text())["templates"]}
        self.assertLessEqual(ids, json.loads((REPO / "HomeScreen/template_dates.json").read_text()).keys())


if __name__ == "__main__":
    unittest.main()
