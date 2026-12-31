"""Offline paired check. Requires Node >=22.18 for TypeScript source execution. Never opens a board."""
import argparse
import itertools
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from route_agent.solver_guide import guide  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--connect", type=Path, required=True)
c = p.parse_args().connect.resolve()
a_data = (ROOT / "route_agent/solver_guide.json").read_bytes()
if a_data != (c / "src/eda/solverGuide.json").read_bytes():
    sys.exit("FAIL: solver catalogue differs across repositories")
d = json.loads(a_data)
rows = list(itertools.product(["list", *d["profiles"]], ["auto", *d["engines"]], ["unbound", "clean", "unknown-write"], [False, True]))
inputs = [dict(scope=s, engine=e, state=x, detail=b) for s,e,x,b in rows]
source = """import { solverGuide } from './src/eda/solverGuide.ts';import fs from 'node:fs';
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0, 'utf8')).map(solverGuide)));"""
result = subprocess.run(["node", "--input-type=module", "-e", source], input=json.dumps(inputs),
                        cwd=c, check=True, capture_output=True, text=True, timeout=30)
if json.loads(result.stdout) != [guide(*row) for row in rows]:
    sys.exit("FAIL: solver lookup disagreement")
print(f"PASS: identical canonical catalogue and {len(rows)} paired responses")
