"""Where PCBWorld lives.

The KiCad engine of this project is PCBWorld's headless KiCad build. From a PCBWorld checkout
it needs the Python packages (``pcb_world``, ``eval``), the built engine (``build_rl/``) and,
for benchmark runs, the prepared datasets.

Check the explicit checkout first, then the World module in lceda-connect,
then the vendored checkout and finally the repository root itself.
Datasets come from ``$PCBWORLD_DATA_ROOT`` or
``<checkout>/var/datasets`` (PCBWorld's default local dataset directory).
"""
from __future__ import annotations

import os
import sys
from importlib import import_module
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[3]     # repository root


def connect_root() -> Path:
    env = os.environ.get("LCEDA_CONNECT_ROOT")
    return Path(env).expanduser().resolve() if env else PACKAGE_ROOT.parent / "lceda-connect"


def pcbworld_root() -> Path:
    env = os.environ.get("PCBWORLD_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    module = connect_root() / "modules" / "pcbworld"
    if (module / "pcb_world").is_dir():
        return module.resolve()
    sub = PACKAGE_ROOT / "third_party" / "PCBWorld"
    if (sub / "pcb_world").is_dir():
        return sub
    return PACKAGE_ROOT


def data_root() -> Path:
    env = os.environ.get("PCBWORLD_DATA_ROOT")
    return Path(env).expanduser() if env else pcbworld_root() / "var" / "datasets"


def ensure_pcbworld_on_path() -> Path:
    """Append the PCBWorld checkout and its built engine module to ``sys.path`` (idempotent).

    Appended, not prepended: an environment that already provides ``pcb_world`` keeps its own.
    """
    root = pcbworld_root()
    for p in (root, engine_build_dir()):
        s = str(p)
        if p.is_dir() and s not in sys.path:
            sys.path.append(s)
    return root


def engine_build_dir() -> Path:
    """Configured binding directory. Defer automatic discovery to a loaded PCBWorld."""
    module = os.getenv("PCBWORLD_KICAD_RL_MODULE_DIR")
    if module:
        return Path(module).resolve()
    build = os.getenv("PCBWORLD_KICAD_RL_BUILD_DIR")
    if build:
        return Path(build).resolve() / "pcbnew" / "python" / "rl"
    resolver = getattr(sys.modules.get("pcb_world.engine"), "router_lib_dir", None)
    if resolver:
        return Path(resolver()).resolve()
    return pcbworld_root() / "build_rl" / "pcbnew" / "python" / "rl"


def engine_version() -> str:
    """Version of the built engine binding (``ENGINE_VERSION`` next to the shared library)."""
    f = engine_build_dir() / "ENGINE_VERSION"
    try:
        return f.read_text().strip() if f.exists() else "unknown"
    except OSError:
        return "unknown"


def installation_status() -> dict:
    """Report import origins separately from the requested checkout. Never load the native module."""
    root = pcbworld_root()
    origins = {}
    for name in ("pcb_world", "eval"):
        try:
            origins[name] = str(Path(import_module(name).__file__).resolve())
        except Exception:  # A broken optional package should not break pipeline status.
            origins[name] = None
    matches = all(origins[n] == str((root / n / "__init__.py").resolve()) for n in origins)
    lib = engine_build_dir()
    built = any((lib / ("kicad_rl_router" + suffix)).is_file() for suffix in EXTENSION_SUFFIXES)
    return {"pcbworld_root": str(root), "pcbworld_sources": matches, "package_origins": origins,
            "engine_module_dir": str(lib), "engine_built": built, "engine_version": engine_version()}


def require_pcbworld() -> dict:
    """Strict LCEDA preflight. Keep ordinary KiCad and simulator workflows independent of this fork."""
    ensure_pcbworld_on_path()
    status = installation_status()
    if not status["pcbworld_sources"]:
        raise RuntimeError(f"Expected pcb_world and eval under {pcbworld_root()}, found {status['package_origins']}")
    if os.getenv("PCBWORLD_ENGINE_ALLOW_MISMATCH"):
        raise RuntimeError("Unset PCBWORLD_ENGINE_ALLOW_MISMATCH for LCEDA")
    try:
        from pcb_world import engine
        from pcb_world.engine import router_client

        if not router_client.ipc_enabled():
            raise RuntimeError("LCEDA requires engine IPC")
        lib = Path(engine.router_lib_dir()).resolve()
        if lib != engine_build_dir():
            raise RuntimeError(f"PCBWorld selected {lib}, expected {engine_build_dir()}")
        status = installation_status()  # PCBWorld may have discovered a build on first use.
        if not status["engine_built"]:
            raise RuntimeError(f"Missing kicad_rl_router in {lib}")
        if not (lib / "ENGINE_CPP_HASH").is_file():
            raise RuntimeError(f"Missing ENGINE_CPP_HASH in {lib}")
        engine.ensure_router_provenance()
        return {**status, "engine_home": engine.engine_home()}
    except Exception as exc:
        raise RuntimeError(f"PCBWorld engine preflight failed: {exc}") from exc


def require_runtime_identity(engine) -> dict:
    """Prefer the public IPC handshake, retaining support for the previous workboard API."""
    get_identity = getattr(engine, "ipc_module_identity", None)
    if get_identity is not None:
        identity = get_identity()
    else:
        router = getattr(engine, "_r", None)
        identity = getattr(getattr(router, "_conn", None), "module_identity", None)
        if identity and not getattr(router, "has_track_arcs", False):
            raise RuntimeError("LCEDA requires copper arc detection")
    if not isinstance(identity, dict) or not identity.get("cpp_hash"):
        raise RuntimeError("Missing stamped engine IPC identity")
    try:
        from pcb_world.engine.provenance import check_runtime_module

        check_runtime_module(str(engine_build_dir()), identity)
    except Exception as exc:
        raise RuntimeError(f"Engine IPC identity verification failed: {exc}") from exc
    return dict(identity)
