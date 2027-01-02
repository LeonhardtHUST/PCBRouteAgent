"""Build a private page ledger from tiny fixtures without requiring Poppler or DjVuLibre."""
import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts import lceda_layout_catalog as catalog


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.books = self.root / "inputs"
        self.books.mkdir()
        # Exercise the checkout policy even when TMPDIR itself is inside the real checkout.
        self.enterContext(patch.object(catalog, "ROOT", self.root))
        self.output = self.root / "runs" / "output"
        self.source = self.books / "renamed.djvu"
        self.source.write_bytes(b"synthetic")
        self.index = self.root / "index"
        self.index.mkdir()
        sha = catalog.source_digest(self.source)
        source = dict(id="sample", workId="book", sha256=sha, format="djvu", extent="unverified", pages=3)
        registry = dict(schemaVersion=1, sources=[source], access="private_local", redistribution="metadata_only", pending=[])
        (self.index / "sources.json").write_text(json.dumps(registry))
        row = dict(sourceId="sample", sha256=sha, state="inspected", physicalPages=[3], printedPages=[1])
        (self.index / "readings.json").write_text(json.dumps(dict(schemaVersion=1, readings=[row], issues=[])))

    def test_djvu_empty_page_does_not_shift_citations_or_mark_text_as_reviewed(self):
        (self.books / "alias.djvu").write_bytes(self.source.read_bytes())
        with patch.object(catalog.shutil, "which", return_value="djvused"), \
                patch.object(catalog.subprocess, "run", return_value=Mock(stdout="version\n")), \
                patch.object(catalog.subprocess, "check_output", side_effect=["3", "first", "", "third"]) as read:
            summary = catalog.catalog([self.books, self.source], self.output, root=self.root)
        self.assertEqual(read.call_args_list[-1].args[0][4], "select 3; print-pure-txt")
        self.assertEqual((summary["files"], summary["aliases"], summary["canonicalPages"]), (1, 1, 3))
        self.assertEqual(summary["canonicalCounts"], {"opened": 1, "inspected": 1, "unread": 2, "parsed": 2, "parserPending": 1})
        self.assertNotIn(str(self.root), json.dumps(summary))
        manifest = self.output / f"manifest-{summary['manifestSha256']}.json"
        self.assertEqual(catalog.source_digest(manifest), summary["manifestSha256"])
        record = json.loads(manifest.read_bytes())["sources"][0]
        self.assertEqual(record["unreadRanges"], [[1, 2]])
        pages = json.loads((self.output / f"pages-{record['pagesSha256']}.json").read_bytes())
        self.assertEqual(pages[1]["method"], "needs_visual_check")
        self.assertEqual((pages[2]["page"], pages[2]["text"], pages[2]["printedPage"]), (3, "third", 1))

    def test_missing_parser_invalid_count_and_unknown_edition(self):
        with patch.object(catalog.shutil, "which", return_value=None):
            report = catalog.catalog([self.source], self.output, root=self.root)
            self.assertEqual(report["canonicalCounts"]["parserPending"], 3)
            self.assertNotIn("parsed", report["canonicalCounts"])
        with patch.object(catalog.shutil, "which", return_value="djvused"), \
                patch.object(catalog.subprocess, "run", return_value=Mock(stdout="version")), \
                patch.object(catalog.subprocess, "check_output", return_value="2"), self.assertRaisesRegex(ValueError, "page count"):
            catalog.catalog([self.source], self.output, root=self.root)
        self.source.write_bytes(b"new edition")
        stale = catalog.catalog([self.source], self.output, root=self.root)
        self.assertEqual(stale["missing"], ["sample"])
        self.assertEqual(stale["unregistered"], [catalog.source_digest(self.source)])
        self.assertEqual(stale["canonicalCounts"], {})

    def test_reuse_checks_the_text_bytes_and_never_overwrites_a_changed_artifact(self):
        book = self.root / "sample"
        book.mkdir()
        text = book / "0001.txt"
        text.write_bytes(b"foo")
        checksum = hashlib.sha256(hashlib.sha256(b"foo").digest()).hexdigest()
        legacy = self.root / "index.json"
        legacy.write_text(json.dumps({"sample": {"sha256": "known", "pages": [{"page": 1, "chars": 3}]}}))
        with patch.object(catalog, "BOOKS", {"sample": (1, "known")}):
            self.assertEqual(catalog._legacy_pages(legacy, "sample", checksum)[0]["text"], "foo")
            text.write_bytes(b"bar")
            with self.assertRaisesRegex(ValueError, "changed legacy text"):
                catalog._legacy_pages(legacy, "sample", checksum)
        sha = catalog._save(book, "pages", b"[]")
        self.assertEqual(catalog._save(book, "pages", b"[]"), sha)
        path = book / f"pages-{sha}.json"
        path.write_text("changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            catalog._save(book, "pages", b"[]")
        self.assertEqual(path.read_text(), "changed")

    def test_private_output_stays_out_of_versioned_sources(self):
        with self.assertRaisesRegex(ValueError, "private output"):
            catalog.catalog([self.source], catalog.ROOT / "route_agent/knowledge", root=self.root)
