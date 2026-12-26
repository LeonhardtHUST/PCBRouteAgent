"""Build a trusted external --agent-entry for one explicit three-rule via chain.

The controller hashes the generated script at preview. Keep rule selection and the
engine identity in that script, never in an unbound environment variable or job file.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from route_agent.engines.kicad.paths import require_pcbworld

from .chain import ViaChain, check_chain, check_options
from .request import load_request, parse_object
from .runner import run_workboard


def _sources(folder: Path) -> dict[str, str]:
    sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.py"))}
    if not {"agent_entry.py", "agent_solver.py", "agent_evidence.py", "project_route.py"} <= sources.keys():
        raise ValueError("expected the lceda-connect controller directory")
    return sources


def _engine() -> dict:
    import agent_solver

    identity = agent_solver.engine_identity()
    if not identity.get("sha256") or not identity.get("cpp_hash"):
        raise ValueError("specify an explicit stamped IPC build")
    return identity


def _solve(request: Path, chain: ViaChain, engine: dict) -> dict:
    import agent_entry
    import agent_evidence
    from pcb_world.lceda.agent import extract_delta, prepare_board

    def route(board, project, net, out, *, prepared, via_layer=None, blind_rule=None):
        if blind_rule is not None or type(via_layer) is not int:
            raise ValueError("expected only --via-layer for the entry inner layer")
        return run_workboard(board, project, net, out, prepared=prepared, via_chain=chain)

    if _engine() != engine:
        raise ValueError("preview engine changed")
    task = load_request(request)
    if task.manual_layer is not None:
        raise ValueError("via chain requires two automatic routing layers")
    reply = agent_entry.solve(request, load_request, prepare_board, route, extract_delta)
    job = task.task_dir
    delta = parse_object((job / "delta.json").read_bytes())
    first, _ = check_chain(delta, chain)
    if reply["config"]["viaLayer"] != first or _engine() != engine:
        raise ValueError("entry layer or engine changed")
    # External entries don't get the bundled adapter's workboard replay for free.
    # The controller separately rejects external jobs with frozen copper or a manual layer.
    agent_evidence.workboards(job, reply, reply["plan"], reply["evidence"], engine, None, [], [])
    task.verify_inputs()
    return reply


def launch(folder: str, sources: dict, chain: ViaChain, engine: dict) -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--request", choices=("request.json",), required=True)
    parser.add_argument("--result", choices=("result.json",), required=True)
    args = parser.parse_args()
    if not sys.flags.isolated or _sources(Path(folder)) != sources:
        raise ValueError("expected isolated Python and unchanged controller")
    check_options(chain)
    require_pcbworld()
    sys.path.insert(0, folder)
    import agent_entry

    reply = _solve(Path(args.request).absolute(), chain, engine)
    agent_entry.publish(Path(args.result), agent_entry.encode(reply))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--controller", required=True, type=Path, help="trusted project_route.py")
    parser.add_argument("--via-chain", nargs=3, required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    check_options(args.via_chain)
    controller = args.controller.resolve(strict=True)
    if controller.name != "project_route.py" or args.out.suffix != ".py":
        parser.error("expected project_route.py and a new .py output")
    folder = controller.parent
    if args.out.parent.resolve() == folder:
        raise ValueError("write the entry outside the controller directory")
    sources = _sources(folder)
    require_pcbworld()
    sys.path.insert(0, str(folder))
    engine = _engine()
    with args.out.open("x", encoding="utf-8") as f:
        f.write("from route_agent.integrations.lceda.chain_entry import launch\n")
        f.write(f"launch({str(folder)!r}, {sources!r}, {args.via_chain!r}, {engine!r})\n")


if __name__ == "__main__":
    main()
