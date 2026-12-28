"""Resolve PCBWorld's LCEDA functions lazily, after the caller's engine preflight."""

from importlib import import_module

# Unversioned deployments exposed prepare_board and extract_delta on the package.
_LEGACY_MODULES = {
    "routing_geometry": "agent",
    "landing_options": "route_signal",
    "route_prepared": "route_signal",
    "route_one": "route_signal",
    "read_board": "readback",
    "compare_copper": "delta",
    "verify_plan_rules": "effective_rules",
}
_FUNCTIONS = ("prepare_board", "extract_delta", *_LEGACY_MODULES)


def __getattr__(name: str):
    if name not in _FUNCTIONS:
        raise AttributeError(name)
    api = import_module("pcb_world.lceda")
    if hasattr(api, "LCEDA_API_VERSION"):
        version = api.LCEDA_API_VERSION
        if type(version) is not int or version != 1:
            raise RuntimeError(f"Unsupported pcb_world.lceda LCEDA_API_VERSION={version!r}")
        for function in _FUNCTIONS:
            if not callable(getattr(api, function, None)):
                raise RuntimeError(f"PCBWorld LCEDA API v1 requires callable {function}")
    elif name in _LEGACY_MODULES:
        api = import_module(f"pcb_world.lceda.{_LEGACY_MODULES[name]}")
        if name == "landing_options":
            name = "_landings"
    return getattr(api, name)
