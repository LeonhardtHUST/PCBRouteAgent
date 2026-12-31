"""PNS driver with an opt-in external proposal stage."""
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.core.types import AutorouteResult
from route_agent.engines.gpuroute import _status
from route_agent.engines.gpuroute.candidate import records
from route_agent.engines.gpuroute.replay import execute
from route_agent.engines.kicad.driver import KiCadDriver


class GpuRouteDriver(KiCadDriver):
    engine_name = "gpuroute"
    backend = "cpu"

    def capabilities(self):
        return super().capabilities() | ({"autoroute"} if _status()["solver_ready"] else set())

    def recovery_evidence(self):
        with TemporaryDirectory(prefix="routeagent-recovery-") as tmp:
            board = Path(tmp) / "snapshot.kicad_pcb"
            self.save(str(board))
            return records(board)

    def autoroute(self, request):
        if not _status()["solver_ready"]:
            return AutorouteResult(ok=False, reason="unavailable: requires gpuroute 0.4.8 in the same Python environment")
        # BoardSession.autoroute owns checkpoint/release/restore (including on exceptions).
        # Never replace the native PNS instance: existing checkpoint handles must stay valid.
        execute(self, request)
        return AutorouteResult(ok=True)
