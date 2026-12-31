"""Check the advisory catalog. Regenerate its digest only after explicit review."""
from __future__ import annotations

import argparse
import json
import unittest

from route_agent.integrations.lceda.knowledge import KNOWLEDGE, build_manifest, knowledge_digest, load_sources
from scripts.lceda_layout_catalog import page_ranges
from scripts.lceda_layout_sources import source_digest


def navigation(manifest: dict | None = None) -> dict:
    """Derive both lookup directions from the reviewed cards, without private texts."""
    if manifest is None:
        manifest = json.loads((KNOWLEDGE / "manifest.json").read_bytes())
        if manifest["release"] != knowledge_digest():
            raise ValueError("knowledge release changed")
    _, sources, readings = load_sources(KNOWLEDGE)
    links = json.loads((KNOWLEDGE / "index/links.json").read_bytes())
    by_source = {}
    for code, source in sources.items():
        if source["extent"] == "out_of_scope":
            continue
        if source["format"] == "markdown":
            if source_digest(KNOWLEDGE.parents[1] / "docs/lceda-pair.md") != source["sha256"]:
                raise ValueError("local report changed")
        unread = [n for n in range(1, (source["pages"] or 0) + 1) if (code, n) not in readings]
        by_source[code] = {"workId": source["workId"], "unreadRanges": page_ranges(unread), "claims": {}}
    claims = {}
    for path in sorted((KNOWLEDGE / "cards").glob("*.json")):
        card = json.loads(path.read_bytes())
        name = card["id"]
        claims[name] = {
            "status": manifest["inactive"].get(name, "advisory_only"),
            "domain": card["domain"], "quantity": card["scope"]["quantity"],
            "unit": card["scope"]["unit"], "variables": card["variables"],
            "tags": sorted(set(card["tags"] + links["tags"].get(name, []))),
            "expectedEvidence": card["expectedEvidence"], "testIds": card["testIds"],
        }
        for ref in card["sourceRefs"]:
            locators = ref.get("physicalPages") or ["lines {}-{}".format(*ref["lines"])]
            for loc in locators:
                by_source[ref["sourceId"]]["claims"].setdefault(str(loc), []).append(name)
    return {"release": manifest["release"], "sources": by_source, "claims": claims}


def claim_suite(index: dict) -> unittest.TestSuite:
    """Only bind card identifiers to test methods in the two designated classes."""
    from route_agent.tests.test_lceda_layout_knowledge import AdvisoryExamples
    from route_agent.tests.test_lceda_study_contract import ContractTests

    suite = unittest.TestSuite()
    for name in sorted({name for claim in index["claims"].values() for name in claim["testIds"]}):
        case = ContractTests if name == "test_comparison_resolution" else AdvisoryExamples
        if name not in unittest.defaultTestLoader.getTestCaseNames(case):
            raise ValueError(f"unbound card test: {name}")
        suite.addTest(case(name))
    return suite


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-manifest", action="store_true", help="record the selected, independently reviewed advisories")
    parser.add_argument("--index", action="store_true", help="print page, domain, evidence and test mappings")
    parser.add_argument("--test-claims", action="store_true", help="run the examples named by all cards, including held cards")
    args = parser.parse_args()
    manifest = build_manifest() if args.write_manifest else None
    index = navigation(manifest)
    if args.write_manifest:
        claim_suite(index)
        (KNOWLEDGE / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(index, ensure_ascii=False, indent=2) if args.index else index["release"])
    if args.test_claims:
        result = unittest.TextTestRunner(verbosity=2).run(claim_suite(index))
        if not result.wasSuccessful() or result.skipped or not result.testsRun:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
