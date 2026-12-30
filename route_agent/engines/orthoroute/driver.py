"""Native replay domain is deliberately narrower than the read-only ORP proposal CLI."""
import math
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.core.types import AutorouteResult
from route_agent.engines.gpuroute.candidate import nm, records
from route_agent.engines.gpuroute.replay import execute
from route_agent.engines.kicad.driver import KiCadDriver
from route_agent.engines.orthoroute.contract import read, run, validate_input, validate_solution


class OrthoRouteDriver(KiCadDriver):
    engine_name = "orthoroute"
    backend = "cpu"
    ortho_root = None
    ortho_orp = None

    def capabilities(self):
        return super().capabilities() | ({"autoroute"} if self.ortho_root and self.ortho_orp else set())

    def recovery_evidence(self):
        with TemporaryDirectory(prefix="routeagent-ortho-recovery-") as tmp:
            p = Path(tmp)/"snapshot.kicad_pcb"
            self.save(str(p))
            return records(p)

    def autoroute(self, request):
        if not self.ortho_root or not self.ortho_orp:
            return AutorouteResult(ok=False, reason="unavailable: frozen ORP and pinned OrthoRoute checkout required")
        if any(n.requires_stage_guidance for n in request.nets):
            raise ValueError("hard stages/transitions require original hop guidance")
        if self.tracks() or self.vias() or self.keepouts() or Path(self._project_path or self._board_path).with_suffix(".kicad_dru").exists():
            raise ValueError("existing copper, obstacles or custom rules unsupported")
        if not math.isfinite(request.timeout_s) or request.timeout_s <= 0:
            raise ValueError("invalid timeout")
        deadline = time.monotonic()+request.timeout_s
        with TemporaryDirectory(prefix="routeagent-ortho-") as tmp:
            p = Path(tmp)
            frozen = p/"input.ORP"
            shutil.copyfile(self.ortho_orp,frozen)
            c = validate_input(read(frozen))
            board = p/"snapshot.kicad_pcb"
            self.save(str(board))
            if any(re.search(r"\(\s*(?:zone|keepout|arc|via|segment|np_thru_hole)(?=\s|\))",obj) for obj in records(board)):
                raise ValueError("saved working board contains unsupported copper/obstacles")
            if c["layers"] != self.layer_names() or c["box"] != tuple(map(nm,self.board_bbox())):
                raise ValueError("ORP does not match working board frame/stack")
            x1,y1,x2,y2 = c["box"]
            corners = [(x1,y1),(x2,y1),(x2,y2),(x1,y2)]
            edges = {tuple(sorted((corners[i],corners[(i+1)%4]))) for i in range(4)}
            outline = [tuple(sorted((tuple(map(nm,s[:2])),tuple(map(nm,s[2:]))))) for s in self.board_outline()]
            if len(outline) != 4 or set(outline) != edges:
                raise ValueError("nonrectangular or ambiguous native outline")
            pads = {}
            for pad in self.pads():
                if pad.pad_type != "smd" or pad.shape.lower() != "circle" or len(pad.layers) != 1 or nm(pad.width_mm) != nm(pad.height_mm):
                    raise ValueError("native replay requires explicitly matched circular SMD pads")
                ident = f"{pad.footprint_ref}@{pad.pad_name}"
                if ident in pads:
                    raise ValueError("ambiguous native pad")
                pads[ident] = (pad.net_name,(nm(pad.x_mm),nm(pad.y_mm)),nm(pad.width_mm),None,pad.layers[0])
            if pads != c["pads"]:
                raise ValueError("native pad and frozen ORP tables differ")
            nets = self.nets()
            reqs = [n.net_code for n in request.nets]
            if len(set(reqs)) != len(reqs) or set(reqs) != self.routable_nets() or set(reqs)&set(request.protected):
                raise ValueError("whole unrouted board request required; protected targets unsupported")
            if {nets[i] for i in reqs} != set(c["wanted"]):
                raise ValueError("native routable nets and ORP differ")
            scopes = {}
            for req in request.nets:
                if not req.layers or len(req.layers) != 1:
                    raise ValueError("native replay only handles one expressly allowed layer per net")
                scope = tuple(map(nm,req.fence)) if req.fence else c["box"]
                _,profile = self.net_profile(req.net_code)
                if any(nm(profile[k+"_mm"]) != w for k,w in c["dims"].items()):
                    raise ValueError("mixed or unstated native rules disagree with ORP")
                scopes[nets[req.net_code]] = (scope,req.layers)
            solution = run(self.ortho_root,frozen,p/"output.ORS",deadline-time.monotonic(),request.passes,"cpu")
            checked = validate_solution(solution,c,spans=(),net_scopes=scopes)
            def proposals(board, name, layer, layers, backend, end):
                rows = [dict(net_name=net,a=[v/1e6 for v in a],b=[v/1e6 for v in b],width=w/1e6,layer=lay)
                        for net,a,b,w,lay in checked["tracks"] if net == name]
                return {"format":"gpuroute-solution","version":1,"tracks":rows,"vias":[],"unrouted":[],"conflicts":{}}
            execute(self,replace(request,timeout_s=deadline-time.monotonic()),solver=proposals)
        return AutorouteResult(ok=True)
