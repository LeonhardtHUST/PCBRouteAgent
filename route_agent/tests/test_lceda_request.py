"""LCEDA v1 request boundary. No host or KiCad installation required."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from route_agent.integrations.lceda.cli import main
from route_agent.integrations.lceda.request import RequestError, load_request


class RequestTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.job = self.root / "request.json"
        self.source = self.root / "inputs" / "board.epcb2"
        self.source.parent.mkdir()
        self.source.write_bytes(b"raw\r\nsource\xff")
        self.snapshot = self.root / "host.json"
        self.snapshot.write_text('{"state":{}}', encoding="utf-8")
        self.data = {
            "schemaVersion": 1, "runId": "test-1", "boardUuid": "pcb1", "nets": ["/SDA"],
            "sourcePath": "inputs/board.epcb2", "snapshotPath": "host.json",
            "sourceDigest": hashlib.sha256(self.source.read_bytes()).hexdigest(),
        }
        self.job.write_text(json.dumps(self.data), encoding="utf-8")

    def test_electrical_and_profile_binding(self):
        routes = [dict(net="A", manualLayers=[15, 32], viaChain=["a", "b", "c"]), dict(net="GND")]
        intent = dict(nets={"GND": dict(role="ground")})
        job = dict(self.data, nets=["A", "GND"], netRoutes=routes, electricalIntent=intent,
                   fabricationProfile="jlc-hdi-1")
        self.job.write_text(json.dumps(job))
        task = load_request(self.job)
        self.assertEqual(task.identity()["electricalIntent"], intent)
        self.assertEqual(task.preparation()["fabricationProfile"], "jlc-hdi-1")
        for data in (dict(job, electricalIntent=None), dict(job, fabricationProfile="other"),
                     dict(job, netRoutes=[dict(net="A"), routes[1]]),
                     dict(self.data, electricalIntent=intent)):
            with self.assertRaises(RequestError):
                self.job.write_text(json.dumps(data))
                load_request(self.job)

    def test_frozen_inputs(self):
        request = load_request(str(self.job))
        self.assertEqual((request.board_uuid, request.run_id, request.nets), ("pcb1", "test-1", ("/SDA",)))
        self.assertEqual((request.source_path, request.snapshot_path), (self.source, self.snapshot))
        request.verify_inputs()
        for path in (self.snapshot, self.source):
            with self.subTest(file=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(RequestError, "digest mismatch"):
                    request.verify_inputs()
                path.write_bytes(original)

    def test_check_request_does_not_authorize_routing(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["check-request", str(self.job)]), 0)
        data = json.loads(output.getvalue())
        self.assertEqual(data["status"], "checked")
        self.assertEqual(data["snapshotDigest"], hashlib.sha256(self.snapshot.read_bytes()).hexdigest())
        self.assertNotIn("plan", data)

    def test_manual_layer_is_explicit_and_bound_to_identity(self):
        for layer in (15, 46):
            self.job.write_text(json.dumps(dict(self.data, manualLayer=layer)))
            req = load_request(self.job)
            self.assertEqual(req.identity()["manualLayer"], layer)
            self.assertEqual(req.preparation()["manualLayer"], layer)
        for layer in (None, 12, 14, 47, True, 15.0, "15"):
            self.job.write_text(json.dumps(dict(self.data, manualLayer=layer)))
            with self.subTest(layer=layer), self.assertRaises(RequestError):
                load_request(self.job)

    def test_invalid_envelope(self):
        for key, values in {
            "schemaVersion": [True, 1.0, 2, "1"],
            "runId": ["", "\t", 1],
            "boardUuid": ["id\x00", None],
            "nets": [None, [], "SDA", ["SDA", "SCL"], ["123"], ["SDA,SCL"], [""], [0]],
            "sourceDigest": [None, "0" * 64],
            "sourcePath": ["../inputs/board.epcb2", str(self.source), "C:/board.epcb2", "a\\b.epcb2", "host.json", "missing.epcb2"],
            "snapshotPath": ["request.json", "/host.json"],
            "unknown": [True],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(RequestError):
                    self.job.write_text(json.dumps({**self.data, key: value}), encoding="utf-8")
                    load_request(self.job)

    def test_multinet_order_and_scope(self):
        routes = [dict(net="/SDA", manualLayers=[15, 18], viaChain=["Entry", "Buried", "Exit"]),
                  dict(net="/SCL", manualLayer=16)]
        multi = self.data | dict(nets=["/SDA", "/SCL"], netRoutes=routes)
        self.job.write_text(json.dumps(multi))
        request = load_request(self.job)
        self.assertEqual(request.identity()["netRoutes"], routes)
        self.assertEqual(request.preparation()["nets"], ["/SDA", "/SCL"])
        for change in (dict(nets=["/SCL", "/SDA"]), dict(netRoutes=routes[::-1]), dict(netRoutes=routes[:1]),
                       dict(nets=["/SDA", "/SDA"]), dict(manualLayer=15),
                       dict(netRoutes=[routes[0] | dict(manualLayer=15), routes[1]]),
                       dict(netRoutes=[routes[0], routes[1] | dict(unknown=True)])):
            self.job.write_text(json.dumps(multi | change))
            with self.subTest(change=change), self.assertRaises(RequestError):
                load_request(self.job)

    def test_frozen_three_via_intent(self):
        intent = dict(manualLayers=[15, 18], viaChain=["TopInner1", "Inner1Inner4", "TopInner4"])
        self.job.write_text(json.dumps(self.data | intent))
        req = load_request(self.job)
        self.assertEqual(req.manual_layers, (15, 18))
        self.assertEqual(req.via_chain, tuple(intent["viaChain"]))
        for key, value in intent.items():
            self.assertEqual(req.identity()[key], value)
            self.assertEqual(req.preparation()[key], value)
        for fields in (dict(manualLayers=[15, 18]), dict(viaChain=intent["viaChain"]),
                       intent | dict(manualLayer=15), intent | dict(manualLayers=[15, 15]),
                       intent | dict(manualLayers=[15, True]), intent | dict(manualLayers=[15, 18.0]),
                       intent | dict(viaChain=["one", "two", "one"]), intent | dict(viaChain=["one", "two", " "])):
            self.job.write_text(json.dumps(self.data | fields))
            with self.subTest(fields=fields), self.assertRaises(RequestError):
                load_request(self.job)

    def test_invalid_json(self):
        for path in (self.job, self.snapshot):
            original = path.read_bytes()
            for raw in (b'[1]', b'{"x":1,"x":2}', b'{"x":NaN}', b'\xff'):
                with self.subTest(file=path.name, raw=raw), self.assertRaises(RequestError):
                    path.write_bytes(raw)
                    load_request(self.job)
            path.write_bytes(original)

    def test_reject_directory_link_even_after_load(self):
        request = load_request(self.job)
        new_dir = self.source.parent.rename(self.root / "other")
        try:
            self.source.parent.symlink_to(new_dir, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(RequestError):
            request.verify_inputs()
        with self.assertRaises(RequestError):
            load_request(self.job)

    def test_reject_hardlink(self):
        (self.root / "alias").hardlink_to(self.source)
        with self.assertRaises(RequestError):
            load_request(self.job)
