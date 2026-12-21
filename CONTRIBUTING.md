# Contributing

Bug reports and pull requests are welcome.

```bash
# From the repository root in a Python 3.12+ virtual environment
pip install -e ".[test]"
python scripts/verify.py core
# Set PCBWORLD_ROOT to a PCBWorld checkout for the full suite
python scripts/verify.py full
```

See [the development harness](docs/development.md) for local hooks, the live IPC
probe and the LCEDA offline entry points.

- Adding a routing engine: [docs/ADDING_AN_ENGINE.md](docs/ADDING_AN_ENGINE.md). A new driver comes with a
  `DriverConformance` test class.
- Agent-side code (`core`, `exec`, `loop`, `guide`, `snapshot`, `cli`) never imports an engine package
  and never branches on an engine name; engine differences are capabilities.
- If you have Allegro: running the bridge check in
  [docs/engines/allegro.md](docs/engines/allegro.md) and reporting the results is a very useful contribution.
- Never commit API keys, run outputs, routed boards, datasets, or files that belong to an EDA vendor.
