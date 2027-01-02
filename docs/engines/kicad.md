# KiCad engine

KiCad's push-and-shove router (PNS), driven through the headless engine of
[PCBWorld](https://github.com/LGAI-Research/PCBWorld). This is the engine the paper's experiments ran on.

- **Needs** a PCBWorld checkout with the engine built: `$PCBWORLD_ROOT`, or a checkout at
  the sibling `lceda-connect/modules/pcbworld`, or `third_party/PCBWorld`. Follow the
  [KiCad installation steps](../../README.md#kicad) to install the agent in the same environment as the engine.
- **Boards**: `.kicad_pcb`; the `.kicad_pro` next to the board supplies the design rules.
- **Capabilities**: everything except `autoroute` (hop-level routing with walkaround and shove, vias,
  `finish`, track cleanup, segment deletion).
- **Scoring**: PCBWorld's official evaluator (`eval.metrics.evaluate_one`); `--reward-config` selects the
  potential function (the paper's tables use `drc_dense_errors_only_eval`). KiCad reports carry the score
  under both `score` and `official`.
- **Datasets**: `$PCBWORLD_DATA_ROOT`, default `<PCBWorld>/var/datasets`. Board lists for the paper's
  splits are in `configs/board_lists/`; `scripts/run_pcbworld.sh` runs them end to end.
- **Native layer plots** for the planner (`snapshot --native`) use `kicad-cli` (`$KICAD_CLI`, PATH, or
  PCBWorld's in-tree build).

`python -m route_agent.cli.pipeline status --engine kicad` shows what was found.
