"""Repository checks shared by local agents and CI. Run from the repository root."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "route_agent/tests"
CORE = ["conformance", "registry", "allegro", "netstage", "packaging", "kit", "kicad_paths"]
LINT = ["route_agent/" + name for name in ("core", "engines", "loop/netstage.py", "testing", "global_planner", "integrations")]


def run(*args: str, **kwargs):
    return subprocess.run([sys.executable, "-m", *args], check=True, cwd=ROOT, **kwargs)


def verify(profile: str) -> None:
    files = [TESTS / f"test_{name}.py" for name in CORE] + sorted(TESTS.glob("test_lceda*.py"))
    if profile == "live":
        root = Path(os.environ["PCBWORLD_ROOT"]).resolve()
        fixture = root / "tests/fixtures/simple_routing_board.kicad_pcb"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "probe"
            run("route_agent.integrations.lceda.cli", "workboard", str(fixture), "--pro",
                str(fixture.with_suffix(".kicad_pro")), "--net", "NET1", "--out", str(out))
            result = json.loads((out / "offline.json").read_text())
            if result["status"] != "offline" or result["net"] != "NET1" or result["added"] < 1:
                raise ValueError("invalid offline probe result")
        return
    run("ruff", "check", "scripts/verify.py", *LINT, *[str(p.relative_to(ROOT)) for p in files])
    if profile == "core":
        run("unittest", *["route_agent.tests." + p.stem for p in files])
    else:
        # The conformance suite skips its KiCad double when imports fail. Make that failure explicit.
        subprocess.run([sys.executable, "-c", "from route_agent.engines.kicad.testing import FakeEngine"], check=True, cwd=ROOT)
        run("unittest", "discover", "-s", "route_agent/tests")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["core", "full", "live"], default="core", nargs="?")
    args = parser.parse_args()
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        with tempfile.TemporaryDirectory() as cache:
            os.environ["MPLCONFIGDIR"] = cache
            os.environ["XDG_CACHE_HOME"] = cache
            verify(args.profile)
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as exc:
        print(f"{args.profile} failed: {exc}", file=sys.stderr)
        return 1
    print(f"{args.profile} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
