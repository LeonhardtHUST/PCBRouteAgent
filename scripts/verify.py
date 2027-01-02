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
CORE = ["conformance", "registry", "allegro", "netstage", "packaging", "model_policy", "kit", "kicad_paths", "pcbworld_env", "observations", "gpuroute", "orthoroute", "solver_guide"]
LINT = ["route_agent/" + name for name in ("core", "engines", "loop/netstage.py", "testing", "global_planner", "integrations")]
LINT.extend(["scripts/pcbworld_env.py", "route_agent/tests/lceda_crossing.py", "scripts/verify-adder-candidate.py"])


def run(*args: str, **kwargs):
    return subprocess.run([sys.executable, "-m", *args], check=True, cwd=ROOT, **kwargs)


def exchange() -> None:
    """Exercise the frozen v1 sample and the controller's bundled isolated adapter."""
    world = Path(os.environ["PCBWORLD_ROOT"]).resolve(strict=True)
    fixture = world / "tests/lceda/fixtures/agent-v1"
    request = str(fixture / "request.json")
    cli = "route_agent.integrations.lceda.cli"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "attempt"
        planned = json.loads(run(cli, "plan", request, "--out", str(out), stdout=subprocess.PIPE).stdout)
        if planned["status"] != "planned" or planned["plan"] != json.loads((fixture / "plan.json").read_bytes()):
            raise ValueError("unexpected SDA plan")
        replay = json.loads(run(cli, "verify-plan", request, "--run", str(out), stdout=subprocess.PIPE).stdout)
        if replay["status"] != "recomputed" or replay["report"] != planned["report"]:
            raise ValueError("independent delta check failed")
    run("unittest", "-v", "route_agent.tests.lceda_crossing")
    controller = Path(os.environ["LCEDA_CONNECT_ROOT"]).resolve(strict=True) / "integrations/pcbworld-m1"
    # The controller starts its own Python with -I, so an editable install is required.
    installed = subprocess.check_output([sys.executable, "-I", "-c", "import route_agent; print(route_agent.__file__)"],
                                        cwd=controller, text=True).strip()
    if Path(installed).resolve() != ROOT / "route_agent/__init__.py":
        raise ValueError("controller Python needs an editable install of this checkout")
    env = dict(os.environ, PCBWORLD_ROOT=str(world), PYTHONPATH=str(world),
               LCEDA_AGENT_FIXTURE=str(fixture), LCEDA_ROUTING_AGENT_PYTHON=sys.executable)
    subprocess.run([sys.executable, "-m", "unittest", "-v", "test_agent_integration.Integration.test_offline"],
                   cwd=controller, env=env, check=True)


def verify(profile: str) -> None:
    if profile != "core":
        connect = Path(os.environ.get("LCEDA_CONNECT_ROOT") or ROOT.parent / "lceda-connect").expanduser().resolve()
        os.environ["LCEDA_CONNECT_ROOT"] = str(connect)
        world = connect / "modules/pcbworld"
        if (world / "pcb_world").is_dir():
            configured = Path(os.environ.setdefault("PCBWORLD_ROOT", str(world))).expanduser().resolve()
            if configured == world.resolve():
                os.environ.setdefault("PCBWORLD_ENGINE_HOME", str(connect / "modules/pcbworld-engine"))
    if profile == "exchange":
        return exchange()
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
    parser.add_argument("profile", choices=["core", "full", "live", "exchange"], default="core", nargs="?")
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
