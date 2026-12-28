"""Check PCBWorld dispatch without a checkout, native bindings or a running engine."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from route_agent.integrations.lceda import multi, world_api

FUNCTIONS = ("prepare_board", "extract_delta", "routing_geometry", "landing_options", "route_prepared",
             "route_one", "read_board", "compare_copper", "verify_plan_rules")


class WorldApiTests(unittest.TestCase):
    def setUp(self):
        self.api = SimpleNamespace(LCEDA_API_VERSION=1, **{name: Mock(name=name) for name in FUNCTIONS})
        self.enterContext(patch.dict(sys.modules, {"pcb_world.lceda": self.api, "pcb_world.lceda.route_signal": None}))

    def test_v1_uses_package_functions_and_preserves_landing_arguments(self):
        for name in FUNCTIONS:
            self.assertIs(getattr(world_api, name), getattr(self.api, name))
        a, b, path, rules = dict(x=0, y=0), dict(x=1, y=1), (1, 2, 1), {}
        self.api.landing_options.return_value = [(0.1, 0.1), (0.9, 0.9)]
        self.assertEqual(multi._landing_options(a, b, path, rules)[0], ((0.1, 0.1), (0.9, 0.9)))
        self.api.landing_options.assert_called_once_with(a, b, path, rules)

    def test_legacy_package_and_internal_functions(self):
        legacy = {
            "pcb_world.lceda": SimpleNamespace(prepare_board=Mock(), extract_delta=Mock()),
            "pcb_world.lceda.agent": SimpleNamespace(routing_geometry=Mock()),
            "pcb_world.lceda.route_signal": SimpleNamespace(_landings=Mock(), route_prepared=Mock(), route_one=Mock()),
            "pcb_world.lceda.readback": SimpleNamespace(read_board=Mock()),
            "pcb_world.lceda.delta": SimpleNamespace(compare_copper=Mock()),
            "pcb_world.lceda.effective_rules": SimpleNamespace(verify_plan_rules=Mock()),
        }
        with patch.dict(sys.modules, legacy):
            for module in legacy.values():
                for name, function in vars(module).items():
                    public = "landing_options" if name == "_landings" else name
                    self.assertIs(getattr(world_api, public), function)

    def test_reject_unknown_version_or_incomplete_v1_before_first_call(self):
        for version in (True, 1.0, "1", None, 2):
            with self.subTest(version=version), patch.object(self.api, "LCEDA_API_VERSION", version):
                with self.assertRaisesRegex(RuntimeError, "LCEDA_API_VERSION"):
                    world_api.prepare_board({}, None)
        for invalid in (None, 1):
            with patch.object(self.api, "route_one", invalid), self.assertRaisesRegex(RuntimeError, "route_one"):
                world_api.prepare_board({}, None)
        del self.api.read_board
        with self.assertRaisesRegex(RuntimeError, "read_board"):
            world_api.prepare_board({}, None)
        self.api.prepare_board.assert_not_called()

    def test_import_error_from_public_function_propagates(self):
        self.api.route_prepared.side_effect = ImportError("missing native dependency")
        with self.assertRaisesRegex(ImportError, "missing native dependency"):
            world_api.route_prepared({})
