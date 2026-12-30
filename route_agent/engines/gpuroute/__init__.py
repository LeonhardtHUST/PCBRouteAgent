"""Opt-in PNS driver with an external, additive gpuroute net-level candidate stage."""
from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError, version

from route_agent.core.registry import EnginePlugin

TESTED_VERSION = "0.4.8"


def _status():
    try:
        installed = version("gpuroute")
    except PackageNotFoundError:
        installed = None
    return {"gpuroute_version": installed, "tested_version": TESTED_VERSION, "solver_ready": installed == TESTED_VERSION,
            "pns": "requires a working PCBWorld KiCad engine", "board_write": "isolated working session only"}


def _open(board_path, project_path=None, **options):
    from route_agent.engines.kicad import ensure_pcbworld_on_path
    ensure_pcbworld_on_path()
    from route_agent.engines.gpuroute.driver import GpuRouteDriver
    from route_agent.engines.kicad.driver import LazyEngine
    backend = options.pop("gpuroute_backend", os.environ.get("ROUTEAGENT_GPUROUTE_BACKEND", "cpu"))
    if backend not in {"cpu", "cuda", "hip"}:
        raise ValueError("gpuroute_backend must be cpu, cuda or hip")
    engine = LazyEngine(board_path, project_path, **options)
    driver = GpuRouteDriver(engine, board_path=engine.board_path, project_path=engine.project_path)
    driver.backend = backend
    return driver


def _evaluator():
    from route_agent.engines.kicad import _evaluator as kicad_evaluator
    return kicad_evaluator()


def _expand(line):
    from route_agent.engines.kicad import _expand_board
    return _expand_board(line)


PLUGIN = EnginePlugin(name="gpuroute", suffixes=(), description="Experimental: gpuroute single-net proposals, KiCad PNS commit/rollback",
                      open_driver=_open, status=_status, evaluator=_evaluator, expand_board=_expand,
                      options={"gpuroute_backend": "cpu (default), cuda or hip"})
