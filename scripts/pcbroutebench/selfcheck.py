"""Run a real native PNS self-check before allowing PNS benchmark cells to execute.

Refuses to write selfcheck.pass unless native routing actually reduces pad groups on
a copy of fixtures/ordinary and restores cleanly. Writes selfcheck.json binding the
Agent commit, PCBWORLD_ROOT, PCBWORLD_KICAD_RL_BUILD_DIR and ENGINE_CPP_HASH stamp.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "selfcheck.json"
    env = os.environ.copy()
    src = ROOT / "fixtures/ordinary"
    with __import__("tempfile").TemporaryDirectory() as tmp:
        d = Path(tmp)
        for name in ("board.kicad_pcb", "board.kicad_pro", "case.json"):
            __import__("shutil").copy2(src / name, d / name)
        r = subprocess.run([sys.executable, "-B", str(ROOT / "pns.py")], cwd=d, env=env, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise SystemExit(f"PNS self-check failed: {r.stderr[-500:]}")
        pns = json.loads((d / "pns.json").read_text())
        import fixtures
        f = json.loads((src / "case.json").read_text())
        (d / "board.kicad_pcb").write_text(fixtures.board(f, pns["tracks"], pns["vias"]))
        r2 = subprocess.run([sys.executable, "-B", str(ROOT / "inspect_board.py"), str(d)], env=env, capture_output=True, text=True, timeout=60)
        if r2.returncode != 0:
            raise SystemExit(f"PNS self-check reopen failed: {r2.stderr[-500:]}")
        ro = json.loads((d / "reopened.json").read_text())
        ok = ro["joined"] == f["targets"] and len(pns["tracks"]) >= 1 and not pns["failed"]
        stamp_file = Path(os.environ["PCBWORLD_KICAD_RL_BUILD_DIR"]) / "pcbnew/python/rl/ENGINE_CPP_HASH"
        doc = {
            "pass": ok,
            "agent_git_head": env.get("AGENT_GIT_HEAD", ""),
            "pcbworld_root": env.get("PCBWORLD_ROOT", ""),
            "engine_cpp_hash": stamp_file.read_text().strip() if stamp_file.exists() else None,
            "tracks_added": len(pns["tracks"]),
            "joined": ro["joined"],
            "router": ro["engine"],
        }
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=2) + "\n")
        if not ok:
            raise SystemExit("PNS self-check did not connect targets: " + json.dumps(doc))
        print(json.dumps(doc))


if __name__ == "__main__":
    main()
