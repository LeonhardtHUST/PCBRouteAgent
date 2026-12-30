"""Read-only OrthoRoute contract tests. Native PNS and the host remain separate."""
import copy
import gzip
import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.core.registry import get_engine, resolve_engine
from route_agent.engines.orthoroute.contract import nm, read, validate_input, validate_solution


def fixture():
    layers = ["F.Cu","In1.Cu","In2.Cu","B.Cu"]
    pad = lambda ref,x: {"id":ref+"@1","component_ref":ref,"net_name":"N","net_id":"N","position":{"x":x,"y":2},
                         "size":{"width":.6,"height":.6},"drill_size":None,"layer":"F.Cu","shape":"circle","angle":0}
    pads = [pad("J1",2),pad("J2",8)]
    d = {"format_version":"1.0","metadata":{},"board":{"layer_count":len(layers),"bounds":{"x_min":0,"y_min":0,"x_max":10,"y_max":10}},
         "pads":pads,"nets":[{"id":"N","name":"N","netclass":"Default","pad_count":2,"is_routable":True,
                              "terminals":[{"pad_id":p["id"],"position":p["position"],"layer":p["layer"]} for p in pads]}],
         "layers":[dict(name=n,stackup_position=i,type="signal",is_routing_layer=True) for i,n in enumerate(layers)],
         "drc_rules":{"default":{"track_width":.24,"clearance":.2,"via_diameter":.4,"via_drill":.15},
                      "netclasses":{},"min_values":{"track_width":.1,"clearance":.1,"via_diameter":.2,"via_drill":.1}},
         "grid_parameters":{"grid_pitch":.4,"coordinate_system":"PCB coordinates in millimeters"}}
    t = {"layer":"F.Cu","start":{"x":2,"y":2},"end":{"x":8,"y":2},"width":.24}
    v = {"position":{"x":5,"y":2},"from_layer":"F.Cu","to_layer":"In2.Cu","diameter":.4,"drill":.15}
    s = {"format_version":"1.0","metadata":{"converged":True},"statistics":{"converged":True,"total_tracks":1,"total_vias":1,
                                                                          "final_overuse_count":0,"final_overflow_cost":0},
         "iteration_metrics":[],"geometry":{"by_net":{"N":{"net_id":"N","tracks":[t],"vias":[v]}},
                                           "all_tracks":[t|{"net_id":"N"}],"all_vias":[v|{"net_id":"N"}],"layer_usage":{"F.Cu":1}}}
    return d,s


class TestOrthoroute(unittest.TestCase):
    def test_frame_provenance(self):
        raw = "PCB coordinates in millimeters, origin at board bounds minimum"
        a = {"x_min":0,"y_min":0,"x_max":10,"y_max":10}
        p,_ = fixture()
        p["grid_parameters"].update(coordinate_system=raw,board_bounds_used=a.copy())
        validate_input(p)
        for edit in (
            lambda p:p["grid_parameters"].update(coordinate_system=raw+"; mirrored"),
            lambda p:p["grid_parameters"].pop("board_bounds_used"),
            lambda p:p["grid_parameters"]["board_bounds_used"].update(x_max=11),
            lambda p:p["board"]["bounds"].update(width=12),
            lambda p:(p["grid_parameters"]["board_bounds_used"].update(x_min=-1),p["board"]["bounds"].update(x_min=-1)),
            lambda p:p["board"].update(cutouts=[{}]),
            lambda p:p["grid_parameters"].update(mirror=True),
            lambda p:p["metadata"].update(copper_projection={"source_tracks":[],"source_vias":[],"board_zone_count":0,"footprint_zone_count":0,"source_keepouts":[{}]}),
            lambda p:p["drc_rules"]["min_values"].update(track_width=.8),
            lambda p:p["drc_rules"]["min_values"].update(require_rules=True),
        ):
            with self.subTest(case=edit), self.assertRaises(ValueError):
                q=copy.deepcopy(p);edit(q);validate_input(q)

    def test_exact_nm_independent_of_context(self):
        for v in ("2.000000000000000000000000000000000001","1e-999999","0.0000004"):
            with self.subTest(value=v),self.assertRaises(ValueError):
                nm(Decimal(v))
        self.assertEqual(nm(Decimal("-1.2345670000000000000000000000")),-1234567)
        self.assertEqual(nm(Decimal("-0e-999999")),0)

    def test_registry_opt_in(self):
        self.assertEqual(get_engine("orthoroute").name,"orthoroute")
        self.assertEqual(resolve_engine("x.kicad_pcb"),"kicad")

    def test_gzip_and_duplicate_refusal(self):
        d,_ = fixture()
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"input.ORP"
            with gzip.open(p,"wt") as stream:
                json.dump(d,stream)
            self.assertEqual(validate_input(read(p))["layers"][2],"In2.Cu")
            p.write_text('{"a":1,"a":2}')
            with self.assertRaisesRegex(ValueError,"duplicate JSON"):
                read(p)

    def test_layer_physical_order_and_span(self):
        d,s = fixture()
        c = validate_input(d)
        with self.assertRaisesRegex(ValueError,"span not explicitly"):
            validate_solution(s,c)
        got = validate_solution(s,c,[("F.Cu","In2.Cu")])
        self.assertEqual(got["vias"],[("N",(5000000,2000000),0,2,400000,150000)])
        with self.assertRaisesRegex(ValueError,"span"):
            validate_solution(s,c,[("F.Cu","In2.Cu")],{"N":(c["box"],["F.Cu","In2.Cu"])})

    def test_obstacles_and_projection_hold(self):
        for key in ("source_tracks","tracks","source_vias","zones","keepouts","holes"):
            d,_ = fixture()
            d[key] = [{"obstacle":"example"}]
            with self.subTest(key=key),self.assertRaises(ValueError):
                validate_input(d)
        d,_ = fixture()
        d["metadata"]["copper_projection"] = {"source_tracks":[],"source_vias":[],"board_zone_count":1,"footprint_zone_count":0}
        with self.assertRaisesRegex(ValueError,"source projection"):
            validate_input(d)

    def test_orp_semantic_mismatch(self):
        for mutation in (
            lambda d:d["layers"][1].update(stackup_position=2),
            lambda d:d["layers"][1].update(is_routing_layer=False),
            lambda d:d["pads"][1].update(net_name="alien"),
            lambda d:d["pads"][0].update(layer="In1.Cu"),
            lambda d:d["pads"][0].update(shape="rect"),
            lambda d:d["pads"][0].update(angle=90),
            lambda d:d["drc_rules"]["netclasses"].update(Power={}),
            lambda d:d["grid_parameters"].update(grid_pitch=.2),
            lambda d:d["nets"][0].update(pad_count=1),
        ):
            d,_ = fixture()
            mutation(d)
            with self.assertRaises(ValueError):
                validate_input(d)

    def test_exit_or_convergence_is_not_acceptance(self):
        d,_ = fixture()
        c = validate_input(d)
        for mutation in (
            lambda s:s["metadata"].update(converged=False),
            lambda s:s["statistics"].update(final_overuse_count=1),
            lambda s:s["statistics"].update(final_overuse_count=False),
            lambda s:s["statistics"].update(total_tracks=True),
            lambda s:s["statistics"].update(total_tracks=2),
            lambda s:s["geometry"]["all_tracks"][0].update(net_id="alien"),
            lambda s:s["geometry"]["all_tracks"][0].update(width=.3),
            lambda s:s["geometry"]["all_tracks"].append(copy.deepcopy(s["geometry"]["all_tracks"][0])),
            lambda s:s["geometry"]["all_vias"][0].update(drill=.3),
            lambda s:s["geometry"]["all_vias"][0].update(from_layer=0),
            lambda s:s["geometry"]["by_net"].clear(),
            lambda s:s["geometry"].update(layer_usage={"F.Cu":2}),
        ):
            _,s = fixture()
            mutation(s)
            with self.assertRaises(ValueError):
                validate_solution(s,c,[("F.Cu","In2.Cu")])

    def test_track_radius_and_scope(self):
        d,s = fixture()
        c = validate_input(d)
        with self.assertRaisesRegex(ValueError,"outside fence"):
            validate_solution(s,c,[("F.Cu","In2.Cu")],{"N":((2000000,0,9000000,10000000),c["layers"])})


if __name__ == "__main__":
    unittest.main()
