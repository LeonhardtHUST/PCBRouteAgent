"""Cross-check the standalone PCBWorld geometry revision and its script adapters."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import lceda_board_sweep_geometry as sweep
from scripts import lceda_native_short_routes as short
from scripts import lceda_native_sim_geometry as sim
from scripts import lceda_shared_geometry as native


class SharedGeometry(unittest.TestCase):
    def test_configured_checkout_must_supply_identical_source(self):
        def probe(world):
            env = dict(os.environ)
            env.pop("PCBWORLD_ROOT", None)
            if world:
                env["PCBWORLD_ROOT"] = str(world)
            return subprocess.run(
                [sys.executable, "-B", "-c", "from scripts import lceda_board_sweep_geometry"],
                cwd=Path(native.__file__).resolve().parents[1], env=env, capture_output=True, text=True,
            )

        self.assertEqual(probe(None).returncode, 0)
        with tempfile.TemporaryDirectory() as tmp:
            upstream = Path(tmp) / "pcb_world/lceda/native_geometry.py"
            upstream.parent.mkdir(parents=True)
            self.assertIn("missing or different PCBWorld native geometry", probe(tmp).stderr)
            upstream.write_bytes(Path(native.__file__).read_bytes())
            self.assertEqual(probe(tmp).returncode, 0)
            upstream.write_text('raise AssertionError("must not import other checkout")')
            mismatch = probe(tmp)
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("missing or different PCBWorld native geometry", mismatch.stderr)

    def test_both_views_resolve_deletion_before_late_old_line(self):
        source = '\n'.join([
            '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"board"}|',
            '{"type":"LINE","ticket":3,"id":"old"}|||',
            '{"type":"LINE","ticket":2,"id":"old"}||{"netName":"A"}|',
            '{"type":"LINE","ticket":1,"id":"real"}||{"netName":"B"}|',
        ])
        pcb, docs = sweep.documents(source)
        self.assertEqual(docs[pcb], {("LINE", "real"): dict(netName="B")})
        self.assertEqual(sim.records(source)["LINE"], {"real": dict(netName="B")})
        for read in (sweep.documents, sim.records):
            with self.assertRaisesRegex(ValueError, "conflicting record ticket"):
                read(source + '\n' + source.splitlines()[2].replace('"A"', '"C"'))

    def test_getter_and_saved_thermal_copper_have_identical_radius(self):
        paths = [[1, 0, "L", 2, 0]]
        item = dict(fill=False, lineWidth=.4, path=dict(complexPolygon=paths))
        owner = dict(PrimitiveId="z", Layer=1, Net="GND")
        state = dict(Pour=[owner], Poured=[dict(owner, PourFills=[item])])
        obstacle, = short.zones(state, expected=1)
        self.assertEqual(obstacle.radius, 2)
        self.assertEqual(obstacle.geometry.length, 10)
        body = dict(pourFill=[dict(fill=False, strokeWidth=.4, path=paths)])
        source = dict(POUR={"z": dict(netName="GND", layerId=15)}, POURED={"z": body})
        self.assertTrue(sim.ground(source).equals(obstacle.geometry.buffer(obstacle.radius)))
        state["Pour"].append(owner)
        with self.assertRaisesRegex(ValueError, "duplicate getter"):
            list(short.zones(state, expected=1))

    def test_aliases_of_same_key_are_ambiguous(self):
        layer = ["LAYER_PHYS", 15]
        rows = {("LAYER_PHYS", json.dumps(layer, separators=sep)): {} for sep in ((",", ":"), (", ", ": "))}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            sweep.keyed(rows, "LAYER_PHYS")
