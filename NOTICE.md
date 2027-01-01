# Third-party notices

## Project licence scope

The inherited PCBRouteAgent project retains its BSD 3-Clause licence in full
(see [LICENSE-BSD-3-Clause.txt](LICENSE-BSD-3-Clause.txt)). The root
[LICENSE](LICENSE) contains Luoyu Public Licence (NoANT), Version 1.0
(LyPL-NA v1), solely for the fork maintainer's original additions and
protectable modifications that LeonhardtHUST is entitled to license.
Upstream files, contributions by other rightsholders, third-party material,
and material with uncertain ownership remain subject to their prior terms.
This does not revoke any earlier valid BSD grants.

```text
LyPL-NA-1.0-NOTICE:START
Project: PCBRouteAgent (LeonhardtHUST fork)
Copyright: 2026 LeonhardtHUST, original contributions only
Covered material: original additions and protectable modifications whose
relicensing rights are held by LeonhardtHUST, including the newly authored
compact observation implementation, its tests and project policy/CI
configuration to the extent independently authored. This notice does not
relicense inherited PCBRouteAgent or PCBWorld code, existing third-party
copyright, separately licensed materials or material of uncertain ownership.
Licence: Luoyu Public Licence (NoANT), Version 1.0
SPDX-License-Identifier: LicenseRef-LyPL-NA-1.0
Licence text: LICENSE
LyPL-NA-1.0-NOTICE:END
```

Where file-level provenance is uncertain, retain the existing BSD grant;
do not infer ownership from the fork or apply additional restrictions to
third-party BSD material. New distributions must include both applicable
licence texts and all required notices. The third-party Claude PR Detector is
referenced as an independent Action, not vendored or relicensed.

## Third-party notices retained

PCBRouteAgent depends on the following work. Historical patch attribution is retained below.

## PCBWorld

- Source: https://github.com/LGAI-Research/PCBWorld (historical integration: `third_party/PCBWorld`, v1.0.1)
- License: BSD 3-Clause, Copyright (c) 2026, LG Management Development Institute Co., Ltd. (LG AI Research)
- Use: PCBRouteAgent imports `pcb_world` (engine wrapper, action primitives, layer mapping, DRC helper)
  and `eval.metrics` (official evaluator) from a PCBWorld checkout. No PCBWorld source file is
  copied into this repository.
- Earlier revisions included `patches/pcbworld-anthropic-claude5-provider.patch`, a modification of
  PCBWorld's `methods/llm_agent/policy/model_provider.py` containing context lines of that file.
  The patch is not shipped in this revision; previously distributed copies remain under PCBWorld's BSD 3-Clause License with the copyright notice above.

## PCBWorld-Engine and KiCad

PCBWorld's routing engine (https://github.com/LGAI-Research/PCBWorld-Engine) is a separate program
under GPLv3 that builds on KiCad. PCBRouteAgent calls it only through PCBWorld's Python interface.
Nothing from the engine or from KiCad is included in or distributed with this repository.

## Datasets

The board lists in `configs/board_lists/` name boards of the PCBWorld test sets by path. The
boards themselves are not distributed here; obtain and prepare them as described by PCBWorld.

## Cadence Allegro

The Allegro engine drives a user's own licensed installation of Cadence Allegro PCB Editor (and,
optionally, Allegro PCB Router) through a SKILL script written for this project. No Cadence software,
documentation or design data is included in or distributed with this repository. Allegro, SKILL and
SPECCTRA are trademarks of Cadence Design Systems, Inc.
