"""python3 -m unittest discover -s scripts -p "test_*.py" """

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_enhanced_manifest as manifests  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
START, END = manifests._UNLOCKED_RULES_START, manifests._UNLOCKED_RULES_END


def exact_rules(text):
    """Address -> (file, code) of the rules above the first one with a *, and the rest of the file."""
    lines, rules = text.splitlines(), {}
    for number, line in enumerate(lines):
        if line.startswith("/"):
            if "*" in line:
                return rules, lines[number:]
            source, target, code = line.split()
            rules.setdefault(source, (target, code))
    return rules, []


class UnlockedRulesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.redirects = self.root / "_redirects"
        self.redirects.write_text(f"/u/list.json /other.json 200\n{START}\n{END}\n\n/u/* /:splat 200\n")

    def template(self, path, locked, **more):
        file = self.root / "Templates" / path
        file.parent.mkdir(parents=True, exist_ok=True)
        stickers = [{"id": "a", "is_transform_locked": locked}, {"id": "photo", "parent_frame_sticker_id": "a"}]
        file.write_text(json.dumps({"stickers": stickers, **more}))
        file.with_name(file.name.split(".")[0] + ".webp").write_bytes(b"")

    def generate(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            manifests.generate_json_template_index(
                self.root / "Templates", self.root / "Templates/templates_index.json"
            )
        return out.getvalue()

    def test_first_name_answers_with_the_unlocked_copy(self):
        self.template("New Year/Let's Party.json", True)
        self.template("New Year/Let's Party.r2.json", False)
        self.template("Love/Always Free.json", False)
        self.generate()
        self.assertEqual(
            self.redirects.read_text(),
            f"/u/list.json /other.json 200\n{START}\n"
            "/u/Templates/New%20Year/Let's%20Party.json /Templates/New%20Year/Let's%20Party.r2.json 200\n"
            f"{END}\n\n/u/* /:splat 200\n",
        )
        first = self.redirects.read_bytes()
        self.generate()
        self.assertEqual(self.redirects.read_bytes(), first)

    def test_special_characters(self):
        """Checked with wrangler dev: this address answers at once, without another redirect."""
        self.template("Love/Me & You, 50% (é).json", True)
        self.template("Love/Me & You, 50% (é).r2.json", False)
        self.generate()
        self.assertIn(
            "\n/u/Templates/Love/Me%20&%20You,%2050%25%20(%C3%A9).json"
            " /Templates/Love/Me%20%26%20You%2C%2050%25%20(%C3%A9).r2.json 200\n",
            self.redirects.read_text(),
        )

    def test_new_copies_replace_the_line(self):
        self.template("Love/Us.json", True)
        self.template("Love/Us.r2.json", False)
        self.generate()
        self.template("Love/Us.r3.json", False)
        self.generate()
        text = self.redirects.read_text()
        self.assertIn("/u/Templates/Love/Us.json /Templates/Love/Us.r3.json 200\n", text)
        self.assertNotIn(".r2.json", text)
        self.template("Love/Us.json", True, corrected=1)
        self.generate()
        text = self.redirects.read_text()
        self.assertIn("/u/Templates/Love/Us.json /Templates/Love/Us.r4.json 200\n", text)
        self.assertNotIn(".r3.json", text)

    def test_nothing_is_written_without_a_safe_place(self):
        self.template("Love/Us.json", True)
        self.template("Love/Us.r2.json", False)
        for text in ("/u/* /:splat 200\n", f"/a/* /b 302\n{START}\n{END}\n", f"{START}\n/u/* /:splat 200\n"):
            self.redirects.write_text(text)
            self.assertIn("::warning::", self.generate())
            self.assertEqual(self.redirects.read_text(), text)
        self.redirects.unlink()
        self.generate()
        self.assertFalse(self.redirects.exists())

    def test_a_star_in_a_name_gets_no_rule(self):
        self.template("Love/5* Us.json", True)
        self.template("Love/5* Us.r2.json", False)
        self.assertIn("::warning::", self.generate())
        self.assertNotIn("/u/Templates/Love/", self.redirects.read_text())

    def test_a_withdrawn_template_is_in_no_list_but_stays_reachable(self):
        self.template("Love/Us.json", True)
        self.template("Love/Test 6.json", True)
        self.template("Love/Test 6.r2.json", False)
        self.template("Dreamy/Test.json", True)
        order = self.root / "Templates/store_order.json"
        order.write_text(json.dumps({"withdrawn": ["love/Test 6", "Dreamy/Test", "Love/Gone"], "packs": ["Love"]}))
        out = self.generate()
        self.assertEqual(out.count("'Love/Gone' not found"), out.count("not found"))
        for name in ("templates_index.json", "templates_index_unlocked.json"):
            doc = json.loads((self.root / "Templates" / name).read_text())
            self.assertEqual([t["id"] for t in doc["templates"]], ["love__us"], name)
            self.assertEqual(doc["pack_order"], ["Love"], name)
        self.assertEqual([t["id"] for t in manifests._collect_regular_templates(self.root / "Templates")[0]], ["love__us"])
        rules = self.redirects.read_text()
        self.assertIn("/u/Templates/Love/Test%206.json /Templates/Love/Test%206.r2.json 200\n", rules)
        self.assertIn("/u/Templates/Dreamy/Test.json /Templates/Dreamy/Test.r2.json 200\n", rules)
        self.assertTrue((self.root / "Templates/Love/Test 6.json").is_file())

    def test_the_published_rules_belong_to_the_published_lists(self):
        def listed(name):
            doc = json.loads((REPO / "Templates" / name).read_text())
            return [f"/Templates/{t['category_folder']}/{t['recipe']}" for t in doc["templates"]]

        rules, rest = exact_rules((REPO / "_redirects").read_text())
        pairs = list(zip(listed("templates_index.json"), listed("templates_index_unlocked.json")))
        for name in json.loads((REPO / "Templates/store_order.json").read_text()).get("withdrawn", []):
            copies = sorted((REPO / "Templates").glob(f"{name}.r*.json"), key=lambda p: int(p.stem.rpartition(".r")[2]))
            pairs += [(f"/Templates/{name}.json", f"/Templates/{name.partition('/')[0]}/{p.name}") for p in copies[-1:]]
        self.assertEqual(
            {unquote(s): unquote(t) for s, (t, _) in rules.items() if s.startswith("/u/Templates/")},
            {"/u/Templates/templates_index.json": "/Templates/templates_index_unlocked.json"}
            | {"/u" + locked: unlocked for locked, unlocked in pairs if locked != unlocked},
        )
        self.assertLessEqual(len(rules), manifests._MAX_EXACT_RULES)
        self.assertFalse([line for line in rest if line.startswith("/") and "*" not in line], "exact rule below a *")
        for source, (target, code) in rules.items():
            self.assertEqual(code, "200", source)
            self.assertTrue((REPO / unquote(target)[1:]).is_file(), target)

    def test_the_workflow_keeps_the_rules_it_writes(self):
        workflow = (REPO / ".github/workflows/generate-manifest.yml").read_text()
        self.assertIn("            _redirects \\\n", workflow.split("git add enhanced_manifest.json", 1)[1])


if __name__ == "__main__":
    unittest.main()
