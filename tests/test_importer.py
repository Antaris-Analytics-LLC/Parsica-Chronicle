import json
import logging
import os
import tempfile
import unittest

from parsica_chronicle.importer import classify, import_export, import_files, parse_bullets, parse_frontmatter, split_line
from parsica_chronicle.store import Store

from helpers import make_config

PROFILE = """---
name: profile
description: who Sam is
---
- [stated] founder of Example Works LLC [s:abc123]
- [stated] 2026-10-16: working style: talks things through at length [s:abc123]
"""

PREFERENCES = """---
name: preferences
description: how he wants things done
---
- [stated] Plain and direct docs, no em dashes [s:abc123]
"""

AREA = """---
name: storefront
description: the inventory product
aliases: [Storefront, the prototype]
sources: [cowork]
---
## Notes
- [stated] 2026-10-12: the dev site runs on AWS under dev.storefront.example [s:1]
- [verified] decided to keep one long chat per topic [s:1]
- [stated] prototype repo lives at /home/sam/storefront/prototype [s:1]
- [inferred] the password reset flow was never finished
   because the mail provider changed [s:1]
- short
- [stated] the dev site runs on AWS under dev.storefront.example [s:2]
"""

PERSON = """---
name: robin
description: a person
---
- [stated] met Sam at a meetup [s:9]
"""


def export(account: str, files: dict[str, str]) -> dict:
    return {
        "account_uuid": account,
        "memory_files": [
            {"path": path, "content": content, "updated_at": "2026-10-17T20:07:30.506679+00:00"}
            for path, content in files.items()
        ],
    }


class ParserTests(unittest.TestCase):
    def test_frontmatter(self):
        meta, start = parse_frontmatter(AREA)
        self.assertEqual(meta["name"], "storefront")
        self.assertEqual(meta["aliases"], ["Storefront", "the prototype"])
        self.assertEqual(start, 6)
        self.assertEqual(parse_frontmatter("- no frontmatter"), ({}, 0))

    def test_bullets_join_continuations_and_skip_headings(self):
        bullets = parse_bullets(AREA, 6)
        texts = [b.text for b in bullets]
        self.assertEqual(len(bullets), 6)
        self.assertTrue(texts[3].startswith("[inferred] the password reset flow was never finished because the mail provider changed"))
        self.assertEqual(bullets[0].line_no, 8)

    def test_split_line(self):
        self.assertEqual(split_line("[stated] 2026-10-12: the dev site [s:1]"), ("the dev site", "stated", "2026-10-12T00:00:00.000000Z"))
        self.assertEqual(split_line("[verified] checked it [s:1]"), ("checked it", "verified", None))
        self.assertEqual(split_line("no prefix at all"), ("no prefix at all", "stated", None))
        self.assertEqual(split_line("[Inferred] guess [s:a] [s:b]"), ("guess", "inferred", None))

    def test_classify(self):
        self.assertEqual(classify("anything", "/preferences.md"), "preference")
        self.assertEqual(classify("see https://example.com for the brand", "/areas/x.md"), "reference")
        self.assertEqual(classify("repo at /home/sam/storefront/prototype", "/areas/x.md"), "reference")
        self.assertEqual(classify("decided to keep one chat per topic", "/areas/x.md"), "decision")
        self.assertEqual(classify("the dev site runs on AWS", "/areas/x.md"), "fact")


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(make_config().db_path)

    def test_mapping(self):
        data = export("0a1b2c3d-1111-4222-8333-444455556666", {
            "/profile.md": PROFILE, "/preferences.md": PREFERENCES, "/areas/storefront.md": AREA, "/people/robin.md": PERSON,
        })
        report = import_export(self.store, data)
        self.assertEqual(report.files, 4)
        self.assertEqual(report.lines, 10)
        self.assertEqual(report.written, 9)
        self.assertEqual(report.exact_duplicates, 1)
        self.assertEqual(report.skipped_short, 0)   # "short" is 5 characters, kept as a fact
        self.assertEqual(report.by_kind, {"fact": 6, "preference": 1, "reference": 1, "decision": 1})

        recent = {r["text"]: r for r in self.store.records_recent(limit=50)}
        self.assertEqual(len(recent), 9)
        dev = recent["the dev site runs on AWS under dev.storefront.example"]
        self.assertEqual(dev["created_at"], "2026-10-12T00:00:00.000000Z")
        self.assertEqual(dev["subject"], "storefront")
        self.assertEqual(dev["tags"], ["storefront", "the prototype", "areas", "import"])
        self.assertEqual(dev["seat"], "0a1b2c3d")
        self.assertEqual(dev["surface"], "import")
        self.assertTrue(dev["session"].startswith("import-"))
        self.assertEqual(dev["sighting_count"], 2)
        self.assertEqual((dev["origin_file"], dev["origin_line"]), ("0a1b2c3d:/areas/storefront.md", 8))

        profile = recent["founder of Example Works LLC"]
        self.assertEqual(profile["pinned"], 0)              # an import never pins: a pin is the user's own words
        self.assertEqual(profile["created_at"], "2026-10-17T20:07:30.506679Z")
        self.assertEqual(recent["Plain and direct docs, no em dashes"]["kind"], "preference")
        self.assertEqual(recent["Plain and direct docs, no em dashes"]["pinned"], 0)
        self.assertEqual(self.store.pinned_records(), [])
        self.assertEqual(recent["decided to keep one long chat per topic"]["source"], "verified")
        self.assertEqual(recent["prototype repo lives at /home/sam/storefront/prototype"]["kind"], "reference")
        self.assertEqual(recent["met Sam at a meetup"]["tags"], ["people", "import"])
        self.assertEqual(recent["met Sam at a meetup"]["pinned"], 0)

    def test_second_run_writes_nothing_and_counts_no_new_sightings(self):
        data = export("0a1b2c3d-1111-4222-8333-444455556666", {"/areas/storefront.md": AREA})
        import_export(self.store, data)
        before = self.store.stats()
        report = import_export(self.store, data)
        self.assertEqual(report.written, 0)
        self.assertEqual(report.exact_duplicates, 0)
        self.assertEqual(report.already_imported, 6)
        self.assertEqual(self.store.stats()["counts"]["records"], before["counts"]["records"])
        dev = self.store.find_record_by_norm("the dev site runs on aws under dev.storefront.example")
        self.assertEqual(dev["sighting_count"], 2)

    def test_same_line_in_two_accounts_comes_in_once(self):
        first = export("0a1b2c3d-1111-4222-8333-444455556666", {"/areas/storefront.md": AREA})
        second = export("9f8e7d6c-aaaa-4bbb-8ccc-ddddeeeeffff", {"/areas/storefront.md": AREA.replace("[s:1]", "[s:7]")})
        import_export(self.store, first)
        report = import_export(self.store, second)
        self.assertEqual(report.written, 0)
        self.assertEqual(report.exact_duplicates, 6)

    def test_credential_lines_are_refused(self):
        logging.getLogger("parsica_chronicle.import").setLevel(logging.ERROR)
        content = "---\nname: x\n---\n- [stated] the key is sk-ant-api03-" + "Q" * 40 + " [s:1]\n- [stated] fine line [s:1]\n"
        report = import_export(self.store, export("0a1b2c3d-1111-4222-8333-444455556666", {"/areas/x.md": content}))
        self.assertEqual((report.refused_credentials, report.written), (1, 1))

    def test_import_files_and_neighbors(self):
        path = os.path.join(tempfile.mkdtemp(), "export.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(export("0a1b2c3d-1111-4222-8333-444455556666", {"/areas/storefront.md": AREA}), handle)
        report = import_files(self.store, [path])
        self.assertEqual(report.written, 5)
        decided = self.store.find_record_by_norm("decided to keep one long chat per topic")
        near = [r["text"] for r in self.store.record_neighbors(decided)]
        self.assertEqual(near, ["the dev site runs on AWS under dev.storefront.example",
                                "prototype repo lives at /home/sam/storefront/prototype"])


if __name__ == "__main__":
    unittest.main()
