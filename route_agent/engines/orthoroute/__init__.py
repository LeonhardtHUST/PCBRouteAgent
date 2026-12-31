"""Opt-in regular-backplane proposal stage. Native work remains with PNS."""
import os
from pathlib import Path

from route_agent.core.registry import EnginePlugin

PIN = "2b2bc1cb83bc1e3e0f34bbcfefd8b926a38ad95d"


def _status():
    home = os.environ.get("ROUTEAGENT_ORTHOROUTE_ROOT")
    orp = os.environ.get("ROUTEAGENT_ORTHOROUTE_ORP")
    return {"reference_commit": PIN, "upstream_checkout": home,
            "checkout_present": bool(home and (Path(home)/"main.py").is_file()),
            "orp_configured": bool(orp and Path(orp).is_file()), "proposal_only": True,
            "pns_replay": "restricted to independently verified single-layer straight segments on blank working copies"}


def _open(board_path, project_path=None, **options):
    from route_agent.engines.kicad import ensure_pcbworld_on_path
    ensure_pcbworld_on_path()
    from route_agent.engines.kicad.driver import LazyEngine
    from route_agent.engines.orthoroute.driver import OrthoRouteDriver
    root = options.pop("orthoroute_root", os.environ.get("ROUTEAGENT_ORTHOROUTE_ROOT"))
    orp = options.pop("orthoroute_orp", os.environ.get("ROUTEAGENT_ORTHOROUTE_ORP"))
    engine = LazyEngine(board_path, project_path, **options)
    driver = OrthoRouteDriver(engine, board_path=engine.board_path, project_path=engine.project_path)
    driver.ortho_root, driver.ortho_orp = root, orp
    return driver


def _evaluator():
    from route_agent.engines.kicad import _evaluator as kicad_evaluator
    return kicad_evaluator()


PLUGIN = EnginePlugin(name="orthoroute", suffixes=(), description="Regular-backplane external OrthoRoute proposals; PNS owns all commits",
                      open_driver=_open, status=_status, evaluator=_evaluator,
                      options={"orthoroute_root": "pinned upstream checkout", "orthoroute_orp": "pre-exported frozen ORP"})
