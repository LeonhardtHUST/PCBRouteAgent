**English** | [简体中文](README_zh.md)

# PCBRouteAgent: an LLM agent for PCB routing, on pluggable routing engines

[![arXiv](https://img.shields.io/badge/arXiv-2611.08175-b31b1b.svg)](https://arxiv.org/abs/2611.08175)
[![License: LyPL-NA v1](https://img.shields.io/badge/License-LyPL--NA%20v1-165e65)](LICENSE) [![Upstream license: BSD 3-Clause](https://img.shields.io/badge/Upstream-BSD_3--Clause-blue.svg)](LICENSE-BSD-3-Clause.txt)

Licence scope: LyPL-NA v1 applies only to the fork maintainer's original contributions that can be relicensed; inherited BSD-3-Clause material and prior grants remain unchanged. See [NOTICE.md](NOTICE.md).

Yue Zhang, Jilei Sun, Liqiang Jing, Yijie Wei, Ruohan Yang

[Paper](https://arxiv.org/abs/2611.08175) | [Project page](https://chip-ai-agent.github.io/research/pcbrouteagent)

PCBRouteAgent routes printed circuit boards with two cooperating roles. A **Global planner** (an LLM
that sees the board as images plus structured data) decides the strategy: which connections go where,
on which layers, in what order. A **Detailed executor** carries the plan out inside a real routing tool
and, when something does not fit, reports structured evidence that the planner uses to revise the plan.

The routing tool is a plug-in. The agent talks to one interface and each tool implements it, so the
same agent routes a KiCad board, an Allegro board, or a board in a tool you add yourself.

<p align="center"><img src="docs/assets/method.png" alt="Overview of the method" width="100%"></p>

This repository continues the code released with the paper
[PCBRouteAgent: How Close Are LLM Agents to Becoming PCB Routing Engineers?](https://arxiv.org/abs/2611.08175).
The [benchmark script](#run-the-paper-splits) uses the paper's KiCad splits. Running a different model or the no-model baseline does not reproduce the paper's model results.

## LCEDA projects

See the [integration boundaries](docs/lceda-boundaries.md), [offline studies](docs/physics-studies.md) and [engineering references](docs/knowledge-ingestion.md). `routeagent-lceda study` calls a paired Connect installation and records violations, missing evidence and unresolved comparisons. Connect handles authorized writes to a project copy and verifies the reopened board.

## Engines

| Engine | Board files | How it routes | Status | Docs |
|---|---|---|---|---|
| `kicad` | `.kicad_pcb` | KiCad's push-and-shove router, through [PCBWorld](https://github.com/LGAI-Research/PCBWorld)'s headless build | complete; the engine of the paper | [kicad.md](docs/engines/kicad.md) |
| `allegro` | `.brd` | Cadence Allegro PCB Editor through a SKILL bridge: hop-level routing, plus Allegro PCB Router when you have its license | **experimental**: tested against a protocol-level fake; the SKILL bridge commands were checked by hand on OrCAD X 26.1 | [allegro.md](docs/engines/allegro.md) |
| `sim` | `.simboard.json` | pure-Python in-memory board | complete; for tests, demos and engine development | [sim.md](docs/engines/sim.md) |
| `gpuroute` | explicit, KiCad copy | additive single-net/layer candidates, guarded PNS replay | experimental; CPU candidate tested, GPU/native host not certified | [guide](docs/gpuroute.md) |
| `orthoroute` | explicit, blank regular ORP | whole-board proposals; via-bearing results are proposal-only | specialist evaluation only; not a production recommendation | [guide](docs/orthoroute.md) |

[Choose an engine](docs/solver-selection.md): `routeagent engines --guide` is read-only. An installed solver is not an accepted board.

The engine is chosen from the board's file suffix; `--engine NAME` or `ROUTEAGENT_ENGINE` override it.

```bash
python -m route_agent.cli.pipeline engines      # list the engines
python -m route_agent.cli.pipeline status       # what is installed on this machine
```

## Quick start

No EDA tool is needed for this. Python 3.12 or newer.

```bash
git clone -b lceda https://github.com/LeonhardtHUST/PCBRouteAgent.git && cd PCBRouteAgent
pip install -e .
python -m route_agent.cli.pipeline bench examples/demo.simboard.json --out runs/demo
```

This routes the demo board on the `sim` engine with the deterministic executor and no model. It prints
a result line (`edges 8/8 … clean_pass=True`) and writes to `runs/demo/`:

| File | Content |
|---|---|
| `routed.simboard.json` | the routed board |
| `bench_report.json` | the score, per-net results and the full execution trace |
| `snapshot.json`, `guide_baseline.json` | what the planner sees, and the plan that was executed |

## Use a model

Without a model the first plan is computed by code and failed connections are skipped. With one, the
Global planner re-plans the connections that fail, using the executor's evidence.

```bash
pip install -e ".[llm]"
mkdir -p ~/.config/routeagent && cp .env.example ~/.config/routeagent/env && chmod 600 ~/.config/routeagent/env
# put your key into that file, then:
python -m route_agent.cli.pipeline status --probe
python -m route_agent.cli.pipeline bench examples/demo.simboard.json --out runs/demo-llm \
    --provider openai --model gpt-4o
```

`--provider` is `openai` or `none` (default). Model calls are billed by the provider;
`scripts/api_spend.py RUN_DIR` reports recorded usage. Use only a verified backend with no fallback to an excluded model; a compatible API alone does not identify the model.

## KiCad

```bash
export PCBWORLD_ROOT=/path/to/PCBWorld
env_name=$(python3 scripts/pcbworld_env.py "$PCBWORLD_ROOT") &&
  (cd "$PCBWORLD_ROOT" && PCBWORLD_ENV="$env_name" bash tools/setup/setup_all.sh) &&
  conda activate "$env_name" &&
  "$CONDA_PREFIX/bin/python" -m pip install -e ".[kicad,llm]" &&
  "$CONDA_PREFIX/bin/python" -m route_agent.cli.pipeline bench BOARD_unrouted.kicad_pcb --out runs/one \
    --provider openai --model gpt-4o --reward-config drc_dense_errors_only_eval
```

Run these commands from PCBRouteAgent in a Conda-initialised shell. Point `PCBWORLD_ROOT` at
the sibling `lceda-connect/modules/pcbworld` (default: `pcbworld-core`) or the standalone
upstream checkout (default: `pcbworld`). With the split installer, export `PCBWORLD_PROFILE`
before setup to select a workload; for example, `rl` uses `pcbworld-rl`, while `full` uses
`pcbworld`. Export `PCBWORLD_ENV` to select your own environment name. Reuse the same
checkout, profile and name when rebuilding. Saved boards use PCBWorld's official evaluator.

## Allegro

```bash
export ROUTEAGENT_ALLEGRO=/path/to/allegro        # if it is not on PATH
python -m route_agent.cli.pipeline bench board.brd --out runs/brd --routing auto
```

`--routing auto` (default) uses Allegro PCB Router for whole nets when it is available and hop-level
routing for what it leaves open; `--routing hops` never uses the router; `--routing router` requires it.

Allegro support is experimental; details are in [docs/engines/allegro.md](docs/engines/allegro.md).

Note: Allegro's API is often unstable. If a run times out, you may need to retry it; this is on
Allegro's side and we cannot optimise it.

## Run the paper splits

```bash
export PCBWORLD_DATA_ROOT=/path/to/datasets       # PCBWorld-Bench test splits, prepared with PCBWorld's tooling
scripts/run_pcbworld.sh                                   # D2, D3-A, D3-B and D3-C
scripts/run_pcbworld.sh -m gpt-4o -s d3b                  # one split
scripts/run_pcbworld.sh -m none -s "d3b d3c"              # without model calls
python scripts/summarize.py runs/<run>                    # result table of a finished run
```

The script routes every board of the chosen splits on the KiCad engine, scores each saved board with
PCBWorld's official evaluator and prints the result table. Options: `-o DIR` output directory, `-n` dry
run, arguments after `--` go to `benchset`.

## Add your own engine

A routing engine is one class (`EngineDriver`) and one registration (`EnginePlugin`), in your own package
if you like. Tools that can read and write their database but have no scriptable router need only six
methods, and a conformance test suite tells you when the driver is right.

- [docs/ADDING_AN_ENGINE.md](docs/ADDING_AN_ENGINE.md): step by step
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how the pieces fit
- [CONTRIBUTING.md](CONTRIBUTING.md): running the tests

## Repository layout

```
route_agent/
  core/        the engine interface (EngineDriver), the session the agent drives, the engine registry
  engines/     kicad, allegro, sim, and kit (base class for tools that only place raw copper)
  snapshot/  guide/  global_planner/  prompts/     what the planner sees, and its plans
  exec/  loop/                                     the Detailed executor and the feedback loop
  cli/         python -m route_agent.cli.pipeline
  testing/     the driver conformance suite
configs/board_lists/   scripts/                    the paper's test splits and the end-to-end runner
docs/        architecture, engine guides, design records
examples/    a demo board for the sim engine
```

## Citation

```bibtex
@misc{zhang2026pcbrouteagentclosellmagents,
      title={PCBRouteAgent: How Close Are LLM Agents to Becoming PCB Routing Engineers?},
      author={Yue Zhang and Jilei Sun and Liqiang Jing and Yijie Wei and Ruohan Yang},
      year={2026},
      eprint={2611.08175},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2611.08175},
}
```

## License

BSD 3-Clause. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md). Routing tools are not part of this
repository: KiCad runs through PCBWorld, Allegro through your own licensed installation.
